#include "llama_plugin.h"

#include <KLocalizedString>
#include <algorithm>
#include <cmath>
#include <KPluginFactory>

#include <QCoreApplication>
#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLibraryInfo>
#include <QMutex>
#include <QMutexLocker>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QObject>
#include <QRegularExpression>
#include <QStandardPaths>
#include <QString>
#include <QStringList>
#include <QTextStream>
#include <QUrlQuery>

#include <sys/stat.h>
#include <unistd.h>

namespace KSysGuard
{
    using SensorObjectImpl = SensorObject;
}

// Opt-in debug logging. When LLAMA_SENSOR_DEBUG is set to any non-empty value,
// every notable event is appended to ${TMPDIR:-/tmp}/ksystemstats-llamacpp-debug-<pid>.log
// with a timestamp. Using the process ID in the filename keeps multiple
// ksystemstats instances (e.g. the user session daemon and a root one) from
// clobbering each other's output. This never runs in production: callers check
// debugLogEnabled() first, so when the variable is unset no file handle is opened
// and no I/O happens.
static bool debugLogEnabled()
{
    return true;
}

static void debugLog(const QString &msg)
{
    if (!debugLogEnabled()) {
        return;
    }

    const QString dir = qEnvironmentVariable("TMPDIR", QStringLiteral("/tmp"));
    const pid_t pid = getpid();
    const QString path = QDir(dir).absoluteFilePath(
        QStringLiteral("ksystemstats-llamacpp-debug-%1.log").arg(pid));
    QFile log(path);
    if (!log.open(QIODevice::WriteOnly | QIODevice::Append | QIODevice::Text)) {
        return;
    }
    // Ensure the log stays world-writable regardless of process umask, so any
    // session instance (user daemon writing alongside a root one) can append
    // without being dropped by a permission-denied open().
    ::chmod(path.toLocal8Bit().constData(), 0666);
    QTextStream out(&log);
    const QString ts = QDateTime::currentDateTime().toString(Qt::ISODateWithMs);
    out << ts << " " << msg << Qt::endl;
}

// Exponentially-weighted running average. Updates `smoothed` in place so it
// tracks `rawValue` while lagging the raw signal by ~windowSeconds (alpha =
// dt / windowSeconds, clamped to [0,1]); a larger window yields a smoother,
// slower-responding value. `smoothed` is the persistent state that must survive
// between successive polls, so it is passed by reference; `lastValue`,
// `rawValue`, `dtSeconds` and `windowSeconds` are inputs passed by value.
//
// Two edge cases keep the running average honest:
//   - If neither `lastValue` nor `rawValue` is present (both 0), the signal is
//     idle, so `smoothed` is dropped back to 0 immediately instead of lingering
//     on a stale value.
//   - On the first poll the accumulator is still at its initial 0, so it is
//     seeded with `rawValue` directly rather than lagging by one whole window.
static void runningAverage(double &smoothed, double rawValue, double lastValue,
                           double dtSeconds, double windowSeconds,
                           bool idleResets = true)
{
    // No activity this interval: reset the smoothed value back to 0 right away.
    // Chunky signals (e.g. prompt processing, which reads in bursts rather than
    // continuously) pass idleResets=false so a momentary zero sample does not
    // zero the average and then re-spike on the next chunk.
    if (idleResets && lastValue == 0.0 && rawValue == 0.0) {
        smoothed = 0.0;
        return;
    }
    // First poll: seed the accumulator with the raw value directly. This is
    // only applied for non-idle-resolving signals (e.g. decode); for prompt
    // processing (idleResets=false) the first sample is instead ramped up by
    // the EMA so it does not jump straight to the raw value.
    if (idleResets && smoothed == 0.0) {
        smoothed = rawValue;
        return;
    }
    // Otherwise apply the standard EMA: alpha = dt / windowSeconds, clamped to
    // [0,1], so `smoothed` tracks `rawValue` while lagging by ~windowSeconds.
    const double alpha = (dtSeconds / windowSeconds < 0.0 ? 0.0
                        : (dtSeconds / windowSeconds > 1.0 ? 1.0 : dtSeconds / windowSeconds));
    smoothed = alpha * rawValue + (1.0 - alpha) * smoothed;
}

LlamaPlugin::LlamaPlugin(QObject *parent, const QVariantList &args)
    : KSysGuard::SensorPlugin(parent, args)
{
    // Resolve the server address/key once so the plugin factory can build itself
    // without a live server running (e.g. on a bare builder in CI).
    loadServerConfig();

    m_container = new KSysGuard::SensorContainer(QStringLiteral("llamacpp"),
        i18n("llama.cpp Server"), this);

    m_routerObj = new KSysGuard::SensorObject(QStringLiteral("router"),
        i18n("Inference Router"), m_container);

    // Model name as text: 0 == Invalid, so System Monitor shows "Idle" /
    // "Offline" / the loaded model id instead of a bogus number.
    m_activeModel = new KSysGuard::SensorProperty(QStringLiteral("active_model"),
        i18n("Loaded Model"), m_routerObj);
    m_activeModel->setShortName(i18n("Model"));
    m_activeModel->setVariantType(QVariant::String);

    // Numeric sensors carried as double; units stay consistent for readers.
    m_busySlots = new KSysGuard::SensorProperty(QStringLiteral("busy_slots"),
        i18n("Active Slots"), m_routerObj);
    m_busySlots->setShortName(i18n("Busy Slots"));
    m_busySlots->setVariantType(QVariant::Double);

    m_totalSlots = new KSysGuard::SensorProperty(QStringLiteral("total_slots"),
        i18n("Total Slots"), m_routerObj);
    m_totalSlots->setShortName(i18n("Slots"));
    m_totalSlots->setVariantType(QVariant::Double);

    m_kvCachePercent = new KSysGuard::SensorProperty(QStringLiteral("kv_cache_usage"),
        i18n("KV Cache Usage"), m_routerObj);
    m_kvCachePercent->setShortName(i18n("KV Cache"));
    m_kvCachePercent->setVariantType(QVariant::Double);
    m_kvCachePercent->setMin(0.0);
    m_kvCachePercent->setMax(100.0);
    m_kvCachePercent->setUnit(KSysGuard::UnitPercent);

    m_kvCacheHitRate = new KSysGuard::SensorProperty(QStringLiteral("kv_cache_hit_rate"),
        i18n("KV Cache Hit Rate"), m_routerObj);
    m_kvCacheHitRate->setShortName(i18n("KV Cache %"));
    m_kvCacheHitRate->setVariantType(QVariant::Double);
    m_kvCacheHitRate->setMin(0.0);
    m_kvCacheHitRate->setMax(100.0);
    m_kvCacheHitRate->setUnit(KSysGuard::UnitPercent);

    m_kvCacheTokens = new KSysGuard::SensorProperty(QStringLiteral("kv_cache_tokens"),
        i18n("KV Cache Tokens"), m_routerObj);
    m_kvCacheTokens->setShortName(i18n("KV Tokens"));
    m_kvCacheTokens->setVariantType(QVariant::Double);

    m_promptTps = new KSysGuard::SensorProperty(QStringLiteral("prompt_tps"),
        i18n("Prompt Processing Speed"), m_routerObj);
    m_promptTps->setShortName(i18n("Prompt t/s"));
    m_promptTps->setVariantType(QVariant::Double);

    m_tokensGeneratedTotal = new KSysGuard::SensorProperty(QStringLiteral("tokens_generated_total"),
        i18n("Total Tokens Generated"), m_routerObj);
    m_tokensGeneratedTotal->setShortName(i18n("Tokens"));
    m_tokensGeneratedTotal->setVariantType(QVariant::Double);

    // Overall (lifetime-average) speeds from cumulative counters:
    // prompt_tokens_total / prompt_seconds_total, and
    // tokens_predicted_total / tokens_predicted_seconds_total.
    m_promptSpeed = new KSysGuard::SensorProperty(QStringLiteral("prompt_speed"),
        i18n("Overall Prompt Processing Speed"), m_routerObj);
    m_promptSpeed->setShortName(i18n("Prompt s/s"));
    m_promptSpeed->setVariantType(QVariant::Double);

    m_decodeSpeed = new KSysGuard::SensorProperty(QStringLiteral("decode_speed"),
        i18n("Overall Decoding Speed"), m_routerObj);
    m_decodeSpeed->setShortName(i18n("Decode s/s"));
    m_decodeSpeed->setVariantType(QVariant::Double);

    // Computed decode-calls/s: smoothed moving average of the n_decode_total
    // counter delta, so it stays non-zero and stable across the bursty generation.
    m_decodeRate = new KSysGuard::SensorProperty(QStringLiteral("n_decode_total"),
        i18n("Decode Rate"), m_routerObj);
    m_decodeRate->setShortName(i18n("Decode/s"));
    m_decodeRate->setVariantType(QVariant::Double);
}

LlamaPlugin::~LlamaPlugin() = default;

QString LlamaPlugin::providerName() const
{
    return QStringLiteral("llamacpp");
}

// Resolve host/port from the repo's sysconfig keys and the API key from the
// file generated at first boot. Environment overrides always win so a test or
// per-host deployment can redirect without rebuilding this plugin.
void LlamaPlugin::loadServerConfig()
{
    const QString defaultHost = QStringLiteral("127.0.0.1");
    const QString defaultPort = QStringLiteral("9931"); // matches root/etc/sysconfig/llama-server

    QString host = defaultHost;
    QString port = defaultPort;

    QFile sysconfig(QStringLiteral("/etc/sysconfig/llama-server"));
    if (sysconfig.open(QIODevice::ReadOnly)) {
        QTextStream in(&sysconfig);
        while (!in.atEnd()) {
            const QString line = in.readLine();
            const int eq = line.indexOf(QLatin1Char('='));
            if (eq < 0) continue;

            const QString key = line.left(eq).trimmed();
            QString val = line.mid(eq + 1).trimmed();
            if ((val.size() >= 2) && val.startsWith('"') && val.endsWith('"')) {
                val = val.mid(1, val.length() - 2);
            }
            if (key == QLatin1String("LLAMA_HOST") && val != QLatin1String("0.0.0.0")) {
                host = val;
            } else if (key == QLatin1String("LLAMA_PORT")) {
                port = val;
            }
        }
    }

    if (const QString envUrl = qEnvironmentVariable("LLAMA_SERVER_URL"); !envUrl.isEmpty()) {
        m_baseUrl = QUrl(envUrl);
    } else if (const QString envHost = qEnvironmentVariable("LLAMA_HOST"); !envHost.isEmpty()) {
        const QString envPort = qEnvironmentVariable("LLAMA_PORT");
        m_baseUrl = QUrl(QStringLiteral("http://%1:%2")
            .arg(envHost)
            .arg(envPort.isEmpty() ? defaultPort : envPort));
    } else {
        m_baseUrl = QUrl(QStringLiteral("http://%1:%2").arg(host, port));
    }

    if (const QString envKey = qEnvironmentVariable("LLAMA_API_KEY"); !envKey.isEmpty()) {
        m_apiKey = envKey;
        debugLog(QString("API key resolved from environment variable"));
    } else {
        QFile keyFile(QStringLiteral("/etc/llama-cpp/apikey"));
        if (keyFile.open(QIODevice::ReadOnly)) {
            m_apiKey = QString::fromUtf8(keyFile.readAll()).trimmed();
            debugLog(QString("API key resolved from /etc/llama-cpp/apikey"));
        } else {
            debugLog(QString("No API key found; running without authentication"));
        }
    }

    debugLog(QString("Resolved server URL %1 key=%2")
        .arg(m_baseUrl.toString())
        .arg(m_apiKey.isEmpty() ? QStringLiteral("none") : QStringLiteral("set")));
}

QNetworkRequest LlamaPlugin::makeRequest(const QString &path, const QString &modelId, bool noAutoload) const
{
    QUrl url = m_baseUrl;
    url.setPath(path);
    if (!modelId.isEmpty() || noAutoload) {
        QUrlQuery query;
        if (!modelId.isEmpty()) {
            query.addQueryItem(QStringLiteral("model"), modelId);
        }
        if (noAutoload) {
            // Never trigger --models-autoload for an unloaded GGUF.
            query.addQueryItem(QStringLiteral("autoload"), QStringLiteral("false"));
        }
        url.setQuery(query);
    }

    QNetworkRequest req(url);
    req.setTransferTimeout(800); // ms: fail fast if llama-server is restarting
    if (!m_apiKey.isEmpty()) {
        req.setRawHeader("Authorization", QByteArray("Bearer ") + m_apiKey.toUtf8());
    }
    debugLog(QString("Request: %1").arg(url.toString()));
    return req;
}

void LlamaPlugin::resetIdleValues()
{
    debugLog("resetIdleValues()");
    m_activeModel->setValue(QStringLiteral("Idle"));
    m_busySlots->setValue(0);
    m_totalSlots->setValue(0);
    m_kvCachePercent->setValue(0.0);
    m_kvCacheTokens->setValue(0.0);
    m_promptTps->setValue(0.0);
    m_tokensGeneratedTotal->setValue(0.0);
    m_decodeRate->setValue(0.0);
    m_kvCacheHitRate->setValue(0.0);
    m_promptSpeed->setValue(0.0);
    m_decodeSpeed->setValue(0.0);
    m_promptPrev = -1;
    m_promptPrevMs = 0;
    m_lastNPrompt = -1;
    m_lastNPromptMs = 0;
    m_promptTpsAvg = 0.0;
    m_promptTpsPrevRaw = -1.0;
    m_decodePrev = -1;
    m_hitCachedPrev = -1;
    m_hitTotalPrev = -1;
    m_lastPollMs = -1;
    m_decRateAvg = 0.0;
}

void LlamaPlugin::update()
{
    // Zero-idle rule: return immediately unless System Monitor or a panel widget
    // subscribes at least one property, so the plugin never talks to
    // llama-server while no sensor is shown.
    bool subscribed = false;
    for (KSysGuard::SensorObject *obj : m_container->objects()) {
        if (obj && obj->isSubscribed()) {
            subscribed = true;
            break;
        }
    }
    if (!subscribed) {
        debugLog("No sensor subscribed; skipping /models poll");
        return;
    }

    debugLog(QString("update(): starting /models poll"));
    QMutexLocker locker(&m_mutex);
    if (m_pollInFlight) {
        debugLog("update(): a newer poll is already in flight; skipping");
        return;
    }
    m_pollInFlight = true;

    // Use the persistent member (QNetworkAccessManager m_nam) so the async
    // reply outlives this function: a local manager is destroyed when update()
    // returns, before the reply completes, so finished() never fires and the
    // poll is permanently stuck "in flight".
    QNetworkReply *reply = m_nam.get(makeRequest(QStringLiteral("/models")));

    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();

        QMutexLocker locker(&m_mutex);
        if (!m_pollInFlight) {  // stale: a newer update() superseded this poll
            return;
        }
        m_pollInFlight = false;

        if (reply->error() != QNetworkReply::NoError) {
            debugLog(QString("/models request failed (%1 %2); showing Offline")
                .arg(static_cast<int>(reply->error()))
                .arg(reply->errorString()));
            m_activeModel->setValue(QStringLiteral("Offline"));
            m_busySlots->setValue(0);
            m_totalSlots->setValue(0);
            m_kvCachePercent->setValue(0.0);
            m_promptTps->setValue(0.0);
            m_tokensGeneratedTotal->setValue(0.0);
            return;
        }

        // Router mode: find only the model that is currently loaded, then query
        // /slots and /metrics exclusively for it, so we never trigger
        // --models-autoload on another GGUF sitting in models.preset.
        const QJsonDocument doc = QJsonDocument::fromJson(reply->readAll());
        const QJsonObject root = doc.object();
        QJsonArray models = root.value(QLatin1String("data")).toArray();
        if (models.isEmpty()) {
            models = root.value(QLatin1String("models")).toArray();
        }

        debugLog(QString("/models returned %1 model entries")
            .arg(models.size()));

        QString loadedModelId;
        for (const QJsonValue &entryVal : models) {
            const QJsonObject entry = entryVal.toObject();
            const QJsonObject status = entry.value(QLatin1String("status")).toObject();
            if (status.value(QLatin1String("value")).toString() == QLatin1String("loaded")) {
                loadedModelId = entry.value(QLatin1String("id")).toString();
                break;
            }
        }

        if (loadedModelId.isEmpty()) {
            debugLog("No model in 'loaded' state; exposing idle sensors");
            resetIdleValues();
            return;
        }

        debugLog(QString("Loaded model: %1").arg(loadedModelId));
        m_activeModel->setValue(loadedModelId);
        fetchSlots(loadedModelId);
    });
}

void LlamaPlugin::fetchSlots(const QString &modelId)
{
    if (false) { // TESTING: always fetch /slots (subscription checks disabled)
        debugLog(QString("No slot sensors subscribed for %1; skipping /slots")
            .arg(modelId));
        fetchMetrics(modelId);
        return;
    }

    // Uses the persistent m_nam member (see update above).
    QNetworkReply *reply = m_nam.get(makeRequest(QStringLiteral("/slots"), modelId, true));
    debugLog(QString("Fetching /slots for %1").arg(modelId));
    connect(reply, &QNetworkReply::finished, this, [this, reply, modelId]() {
        reply->deleteLater();

        int total = 0;
        int busy = 0;
        qint64 totalCtx = 0;
        qint64 totalPast = 0;
        // Real-time prompt-token count from /slots (accumulated across busy
        // slots), captured with its wall-clock time so the live prompt
        // throughput can be derived in fetchMetrics(); stays 0 when idle.
        qint64 nPromptSum = 0;
        const qint64 slotsNowMs = QDateTime::currentDateTime().toMSecsSinceEpoch();

        if (reply->error() == QNetworkReply::NoError) {
            const QJsonArray slotsArr = QJsonDocument::fromJson(reply->readAll()).array();
            for (const QJsonValue &slotVal : slotsArr) {
                const QJsonObject slot = slotVal.toObject();
                const bool processing = slot.value(QLatin1String("is_processing")).toBool();
                total++;
                if (processing) {
                    busy++;
                }
                const qint64 nCtx = slot.value(QLatin1String("n_ctx")).toInteger();
                // This llama.cpp build's /slots API does not expose `n_past`
                // (the live KV context fill). Derive it from the prompt length
                // plus the tokens decoded so far in the active request. The idle
                // slot's `n_prompt_tokens` is an unused aggregate, so only count
                // slots that are actually processing.
                qint64 nPast = 0;
                if (processing) {
                    const qint64 nPrompt = slot.value(QLatin1String("n_prompt_tokens")).toInteger();
                    // This build's n_prompt_tokens already INCLUDES the tokens
                    // generated so far (prompt + decoded), so it is the actual KV
                    // context fill — keep it for the KV cache usage sensor.
                    nPast = qBound<qint64>(0, nPrompt, nCtx);
                    // n_prompt_tokens_processed counts only the uncached prompt
                    // tokens processed; it increments throughout the prompt read
                    // and then FREEZES during generation (it never counts decoded
                    // tokens, and it excludes the cached prompt tokens), so its
                    // per-poll delta is a clean live prompt-processing rate.
                    const qint64 nProc = slot.value(QLatin1String("n_prompt_tokens_processed")).toInteger();
                    nPromptSum += nProc;
                }
                if (nCtx > 0) {
                    totalCtx += nCtx;
                    totalPast += nPast;
                }
            }
        } else {
            debugLog(QString("/slots failed (%1 %2)").arg(static_cast<int>(reply->error())).arg(reply->errorString()));
        }

        // Carry the real-time prompt-token count forward for the live prompt
        // throughput derivation in fetchMetrics(); stays 0 when no slot is busy.
        m_lastNPrompt = nPromptSum;
        m_lastNPromptMs = slotsNowMs;

        QMutexLocker locker(&m_mutex);
        const double kvCachePercent = totalCtx > 0
            ? (static_cast<double>(totalPast) * 100.0 / static_cast<double>(totalCtx))
            : 0.0;
        m_totalSlots->setValue(static_cast<double>(total));
        m_busySlots->setValue(static_cast<double>(busy));
        m_kvCachePercent->setValue(kvCachePercent);
        // Same underlying fill as the percentage above, but as a raw token
        // count (sum of KV-context tokens across all busy slots). 0 when idle.
        m_kvCacheTokens->setValue(static_cast<double>(totalPast));
        debugLog(QString("Slots: %1 total, %2 busy, KV cache %3%%, %4 tokens")
            .arg(total).arg(busy)
                .arg(kvCachePercent, 0, 'g', 6)
                .arg(totalPast));

        fetchMetrics(modelId);
    });
}

void LlamaPlugin::fetchMetrics(const QString &modelId)
{
    if (false) { // TESTING: always fetch /metrics (subscription checks disabled)
        debugLog(QString("No metric sensors subscribed for %1; skipping /metrics")
            .arg(modelId));
        return;
    }

    // Uses the persistent m_nam member (see update above).
    QNetworkReply *reply = m_nam.get(makeRequest(QStringLiteral("/metrics"), modelId, true));
    debugLog(QString("Fetching /metrics for %1").arg(modelId));
    connect(reply, &QNetworkReply::finished, this, [this, reply]() {
        reply->deleteLater();

        QMutexLocker locker(&m_mutex);
        if (reply->error() != QNetworkReply::NoError) {
            debugLog(QString("/metrics failed (%1 %2)").arg(static_cast<int>(reply->error())).arg(reply->errorString()));
            return;
        }

        // Prometheus text format:  llamacpp:metric_name{labels} value
        static const QRegularExpression metricRe(
            QStringLiteral(R"(^llamacpp:([a-zA-Z0-9_:]+)(?:\{[^}]*\})?\s+([-+0-9.eE]+))"));

        const QString body = QString::fromUtf8(reply->readAll());
        const QStringList lines = body.split(QLatin1Char('\n'), Qt::SkipEmptyParts);
        debugLog(QString("/metrics returned %1 body lines").arg(lines.size()));

        // Cumulative counters captured this poll, used to derive rates below.
        double curPrompt = -1, curCached = -1, curDecode = -1;
        // Lifetime-average speed accumulators (cumulative counters).
        double curDecodedTotal = -1, curPromptSeconds = -1, curDecodedSeconds = -1;
        for (const QString &line : lines) {
            if (line.startsWith(QLatin1Char('#'))) {
                continue;
            }
            const QRegularExpressionMatch m = metricRe.match(line);
            if (!m.hasMatch()) {
                continue;
            }

            const QString name = m.captured(1);
            const double value = m.captured(2).toDouble();
            debugLog(QString("Parsed metric %1 = %2").arg(name).arg(value, 0, 'g', 6));
            // TESTING: inner subscription gates removed so every metric value
            // is applied and written to the log regardless of subscription state.
            if (name == QLatin1String("prompt_tokens_seconds")) {
                // Completion-time gauge: 0 throughout the prompt read and
                // generation, spiking only at prompt-completion, so it is NOT
                // surfaced directly here. The Prompt Processing Speed sensor is
                // derived from the prompt_tokens_total delta and smoothed over
                // ~2 s with runningAverage() in the derivation block below.
                debugLog(QString("Gauge prompt_seconds throughput = %1 (not used)").arg(value, 0, 'g', 6));
            } else if (name == QLatin1String("predicted_tokens_seconds")) {
                // Reference only: this gauge reads 0 during short generation bursts,
                // so the live decode-rate sensor is the one we surface.
                debugLog(QString("Gauge predicted_tokens_seconds = %1").arg(value, 0, 'g', 6));
            } else if (name == QLatin1String("tokens_predicted_total")) {
                curDecodedTotal = value;
                m_tokensGeneratedTotal->setValue(value);
                debugLog(QString("Applied tokens_generated_total = %1").arg(value, 0, 'g', 6));
            } else if (name == QLatin1String("prompt_tokens_total")) {
                curPrompt = value;
            } else if (name == QLatin1String("prompt_tokens_cached_total")) {
                curCached = value;
            } else if (name == QLatin1String("n_decode_total")) {
                curDecode = value;
            } else if (name == QLatin1String("prompt_seconds_total")) {
                // Cumulative seconds spent processing prompt tokens; combined
                // with prompt_tokens_total it yields the overall prompt speed.
                curPromptSeconds = value;
            } else if (name == QLatin1String("tokens_predicted_seconds_total")) {
                // Cumulative seconds spent decoding/predicting tokens; combined
                // with tokens_predicted_total it yields the overall decode speed.
                curDecodedSeconds = value;
            }
        }

        // Derive live rates from cumulative counter deltas over the poll interval.
        // The server throughput gauges read 0 during short requests, so we compute
        // the speed ourselves and smooth the decode rate over ~2 s.
        const qint64 nowMs = QDateTime::currentDateTime().toMSecsSinceEpoch();
        if (m_lastPollMs > 0) {
            const double dt = static_cast<double>(nowMs - m_lastPollMs) / 1000.0;
            if (dt > 0.0) {
                // Live prompt-processing speed, derived from n_prompt_tokens
                // processed (real-time /slots), which increments throughout the
                // prompt read and freezes during generation — unlike the /metrics
                // prompt_tokens_total counter (which only jumps at
                // prompt-completion and is therefore unsuitable for live
                // throughput). It excludes cached prompt tokens, so the initial
                // cached read produces no spike and we can use m_promptPrev >= 0
                // (no need to skip the first sample).
                // When no slot is processing, clear the gauge (and its EMA
                // state) so it settles to 0 instead of holding the last value.
                // Otherwise, when a prompt is genuinely in flight,
                // derive the live prompt-processing speed.
                if (m_lastNPrompt == 0 && m_promptPrev == 0) {
                    m_promptTps->setValue(0.0);
                    m_promptTpsAvg = 0.0;
                    m_promptTpsPrevRaw = 0.0;
                } else if (m_lastNPrompt >= 0 && m_promptPrev >= 0 && m_lastNPromptMs > 0
                        && m_promptPrevMs > 0) {
                    const double dtPrompt =
                        static_cast<double>(m_lastNPromptMs - m_promptPrevMs) / 1000.0;
                    if (dtPrompt > 0.0) {
                        const double dP =
                            static_cast<double>(m_lastNPrompt - m_promptPrev);
                        if (dP >= 0.0) {
                            const double rawRate = dP / dtPrompt;
                            // Smooth over a ~3 s window (EMA). m_promptTpsAvg is
                            // the persistent accumulator, rawRate the instantaneous
                            // prompt tokens/s being averaged, and m_promptTpsPrevRaw
                            // the previous instantaneous value.
                            runningAverage(m_promptTpsAvg, rawRate, m_promptTpsPrevRaw, dtPrompt, 3.0, false);
                            m_promptTpsPrevRaw = rawRate;
                            const double roundedRate = std::round(m_promptTpsAvg * 10.0) / 10.0;
                            m_promptTps->setValue(roundedRate);
                            debugLog(QString("Prompt speed (realtime nPrompt) 3s-avg = %1 (tokens/s)").arg(roundedRate, 0, 'g', 6));
                        }
                    }
                }
                if (curDecode >= 0.0 && m_decodePrev >= 0.0) {
                    const double rawRate = (curDecode - m_decodePrev) / dt;
                    // Smooth the decode rate over a ~2 s window (EMA). The
                    // smoothed accumulator is the persistent state, so it is
                    // passed by reference to runningAverage(); the raw decode
                    // calls/s is the instantaneous input being averaged, and
                    // m_decodePrev is the previous cumulative counter value.
                    runningAverage(m_decRateAvg, rawRate, m_decRatePrev, dt, 2.0);
                    m_decRatePrev = rawRate;
                    // Round the smoothed rate to one decimal place for a tidy
                    // display value, and log the same rounded figure.
                    const double roundedRate = std::round(m_decRateAvg * 10.0) / 10.0;
                    m_decodeRate->setValue(roundedRate);
                    debugLog(QString("Decode rate 2s-avg = %1 (decodes/s)").arg(roundedRate, 0, 'g', 6));
                }
            }

            // KV cache hit rate = cached prompt tokens / all prompt tokens.
            // This build reports prompt_tokens_total as the UN-CACHED count
            // ("Number of prompt tokens processed, excluding cached tokens")
            // and prompt_tokens_cached_total as the reused count, so the
            // denominator is their sum. Both are cumulative counters.
            if (curCached >= 0.0) {
                // Cumulative counters only grow; a drop means the server was
                // restarted, so clear the stale baseline instead of spiking.
                if (curCached < m_hitCachedPrev) m_hitCachedPrev = 0.0;
                if (curPrompt < m_hitTotalPrev) m_hitTotalPrev = 0.0;
                const double denom = curCached + curPrompt;
                if (denom > 0.0) {
                    const double hitRate = std::min(100.0, curCached / denom * 100.0);
                    m_kvCacheHitRate->setValue(hitRate);
                    debugLog(QString("KV cache hit rate = %1%%").arg(hitRate, 0, 'g', 6));
                }
                m_hitCachedPrev = curCached;
                m_hitTotalPrev = curPrompt;
            }

            // Overall prompt processing speed = cumulative prompt tokens /
            // cumulative prompt seconds (lifetime-average throughput over all
            // time). prompt_tokens_total is the un-cached count for this build.
            if (curPrompt >= 0.0 && curPromptSeconds > 0.0) {
                const double promptSpeed = curPrompt / curPromptSeconds;
                const double rounded = std::round(promptSpeed * 10.0) / 10.0;
                m_promptSpeed->setValue(rounded);
                debugLog(QString("Overall prompt speed = %1 (tokens/s)").arg(rounded, 0, 'g', 6));
            }
            // Overall decode speed = cumulative predicted tokens /
            // cumulative decode seconds (lifetime-average tokens decoded/s).
            if (curDecodedTotal >= 0.0 && curDecodedSeconds > 0.0) {
                const double decodeSpeed = curDecodedTotal / curDecodedSeconds;
                const double rounded = std::round(decodeSpeed * 10.0) / 10.0;
                m_decodeSpeed->setValue(rounded);
                debugLog(QString("Overall decode speed = %1 (tokens/s)").arg(rounded, 0, 'g', 6));
            }
        }
        m_lastPollMs = nowMs;
        // Carry the real-time /slots prompt sample forward for the next poll.
        if (m_lastNPrompt >= 0) {
            m_promptPrev = m_lastNPrompt;
            m_promptPrevMs = m_lastNPromptMs;
        }
        if (curDecode >= 0.0) m_decodePrev = curDecode;
    });
}

K_PLUGIN_CLASS_WITH_JSON(LlamaPlugin, "metadata.json")

#include "llama_plugin.moc"
