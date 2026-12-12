/*
 * llamora-add-pi-widget.js
 *
 * Plasma updates script — auto-injects the Llamora pi-agent widget into the
 * bottom panel on every user login. Dropped into
 *   /usr/share/plasma/shells/org.kde.plasma.desktop/contents/updates/
 *
 * Why this approach:
 *   - Avoids RPM file conflicts (no %files entry needed beyond this one).
 *   - Works even if the user already logged in before dnf upgrade finished on
 *     first boot — Plasma runs updates scripts once per user per login.
 *   - Automatically applies to any future users created on the system.
 *   - Runs with the user's Plasma context, so widget geometry/config is
 *     applied in-session (no need to touch appletsrc as root).
 *
 * Widget ID: org.kde.plasma.kdeaichat  (installed by kde-aichat-install.py)
 *
 * The widget is inserted right before the system tray widget so it sits
 * between the Application Launcher and System Tray.  If the tray isn't found
 * the widget is appended to the end instead.
 */

var targetWidgetType = "org.kde.plasma.kdeaichat";

function checkPanels() {
    var allPanels = panels();

    for (var i = 0; i < allPanels.length; i++) {
        var panel = allPanels[i];
        if (panel.location !== "bottom") continue;

        if(addToPanel(panel)) break;
    }
}

function addToPanel(panel) {
    var widgetIds = panel.widgetIds || [];
    var alreadyPresent = false;
    var trayWidget = null;

    for (var j = 0; j < widgetIds.length; j++) {
        var w = panel.widgetById(widgetIds[j]);
        if (!w) continue;

        if (w.type === targetWidgetType) {
            alreadyPresent = true;
            break;
        }
        if (w.type === "org.kde.plasma.systemtray") {
            trayWidget = w;
        }
    }

    if (alreadyPresent) {
        return true;
    }

    panel.currentConfigGroup = ["General"];
    var orderStr = panel.readConfig("AppletOrder", "");
    var order = orderStr ? orderStr.split(";").filter(Boolean) : widgetIds.map(String);

    var newWidget = panel.addWidget(targetWidgetType);
    if (trayWidget) {
        var trayPos = order.indexOf(String(trayWidget.id));
        if (trayPos >= 0) {
            order.splice(trayPos, 0, newWidget.id);
        } else {
            order.push(newWidget.id);
        }
        panel.writeConfig("AppletOrder", order.join(";"));
    }

    // Write the widget configuration
    if (newWidget) {
        newWidget.currentConfigGroup = ["General"];
        newWidget.writeConfig("usePi", true);
    }

    return true;
}

if (knownWidgetTypes.includes(targetWidgetType)) {
    checkPanels();
} else {
    print( targetWidgetType + " is not installed :(");
}
