#pragma once

#include <QMutex>
#include <QNetworkAccessManager>
#include <QString>
#include <QUrl>
#include <QVariantList>

#include <systemstats/SensorContainer.h>
#include <systemstats/SensorObject.h>
#include <systemstats/SensorPlugin.h>
#include <systemstats/SensorProperty.h>

/*
 * ksystemstats plugin that reports inference state from a router-mode
 * llama-server (127.0.0.1:9931 by default).
 *
 * Router-mode correctness rule (critical):
 *   1. First GET /models to find the entry whose status.value == "loaded".
 *   2. NEVER query /slots or /metrics on any other model id, because in router
 *      mode hitting those endpoints for an unloaded model triggers
 *      --models-autoload and pulls GGUF weights into VRAM.
 *   3. If no model is loaded, expose numeric sensors as 0 and the model-name
 *      sensor as "Idle".
 *
 * Zero idle overhead: update() returns immediately unless at least one sensor
 * property is subscribed (no network I/O while System Monitor is closed).
 */
class LlamaPlugin : public KSysGuard::SensorPlugin
{
    Q_OBJECT

public:
    explicit LlamaPlugin(QObject *parent = nullptr, const QVariantList &args = {});
    ~LlamaPlugin() override;

    QString providerName() const override;
    void update() override;

private:
    // Resolve the server address/key from image config + environment.
    void loadServerConfig();

    // Chained async fetches; metrics only runs after slots resolves.
    void fetchSlots(const QString &modelId);
    void fetchMetrics(const QString &modelId);

    // Convenience request builder + the idle-sensor reset used when no model
    // is loaded, so their .cpp definitions link and are callable.
    QNetworkRequest makeRequest(const QString &path, const QString &modelId = QString(),
                                bool noAutoload = false) const;
    void resetIdleValues();

    QUrl m_baseUrl;                 // server base URL, resolved by loadServerConfig()
    QString m_apiKey;               // bearer key, or empty if none configured

    QMutex m_mutex;                 // guards state and the in-flight chain
    bool m_pollInFlight = false;

    QNetworkAccessManager m_nam;

    KSysGuard::SensorContainer *m_container = nullptr;
    KSysGuard::SensorObject *m_routerObj = nullptr;

    KSysGuard::SensorProperty *m_activeModel = nullptr;          // text  ("Idle" / "Offline" / model id)
    KSysGuard::SensorProperty *m_busySlots = nullptr;            // double (== 0 when Idle/Offline)
    KSysGuard::SensorProperty *m_totalSlots = nullptr;           // double
    KSysGuard::SensorProperty *m_kvCachePercent = nullptr;       // double 0..100
    KSysGuard::SensorProperty *m_kvCacheHitRate = nullptr;       // double 0..100 %
    KSysGuard::SensorProperty *m_kvCacheTokens = nullptr;        // double tokens
    KSysGuard::SensorProperty *m_promptTps = nullptr;            // double tokens/s
    KSysGuard::SensorProperty *m_tokensGeneratedTotal = nullptr; // double cumulative
    KSysGuard::SensorProperty *m_decodeRate = nullptr;           // double decode-calls/s (smoothed)
    KSysGuard::SensorProperty *m_promptSpeed = nullptr;          // double tokens/s (cumulative avg)
    KSysGuard::SensorProperty *m_decodeSpeed = nullptr;          // double tokens/s (cumulative avg)

    // State for deriving rates from cumulative counter deltas. The server gauges
    // (predicted_tokens_seconds / prompt_tokens_seconds) read 0 during short
    // requests, so we compute the speed ourselves and smooth it over ~2 s.
    // Live prompt throughput is derived from the REAL-TIME n_prompt_tokens
    // exposed by /slots (it increments throughout the prompt read), not the
    // /metrics prompt_tokens_total counter (which only jumps at completion).
    qint64 m_lastNPrompt = -1;   // current real-time prompt-token count (/slots)
    qint64 m_lastNPromptMs = 0;  // wall-clock ms when m_lastNPrompt was sampled
    qint64 m_promptPrev = -1;    // previous real-time prompt-token count (/slots)
    qint64 m_promptPrevMs = 0;   // wall-clock ms of that previous sample
    // Prompt-throughput smoothing state (mirrors the decode-rate accumulators):
    // the smoothed ~2 s EMA accumulator and the previous instantaneous rate.
    double m_promptTpsAvg = 0.0;      // smoothed prompt throughput (tokens/s)
    double m_promptTpsPrevRaw = -1.0; // previous raw prompt tokens/s
    double m_decodePrev = -1;  // last n_decode_total
    double m_hitCachedPrev = -1; // last prompt_tokens_cached_total (reset guard)
    double m_hitTotalPrev  = -1; // last prompt_tokens_total        (reset guard)
    qint64 m_lastPollMs = -1;  // wall-clock ms of the prior metrics poll
    double m_decRateAvg = 0;   // exponentially smoothed decode-calls/s (~2 s window)
    double m_decRatePrev = -1;  // previous value for m_decRateAvg
};
