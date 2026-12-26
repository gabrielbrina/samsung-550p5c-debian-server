(function () {
  "use strict";

  var STATUS_URL = "/assets/status.json";
  var POLL_MS = 60000;
  var STALE_SECONDS = 15 * 60;

  function setText(el, text) {
    if (el) {
      el.textContent = text;
    }
  }

  function addItem(list, label, value) {
    var li = document.createElement("li");
    li.textContent = label + ": " + value;
    list.appendChild(li);
  }

  function formatBytesGiB(bytes) {
    if (typeof bytes !== "number" || !isFinite(bytes) || bytes < 0) {
      return "—";
    }
    return (bytes / (1024 * 1024 * 1024)).toFixed(1) + " GiB";
  }

  function clearList(list) {
    while (list.firstChild) {
      list.removeChild(list.firstChild);
    }
  }

  function renderUnavailable(reason) {
    var stateEl = document.getElementById("brina-health-state");
    var listEl = document.getElementById("brina-health-details");
    var metaEl = document.getElementById("brina-health-meta");
    setText(stateEl, "ALERTA: " + reason);
    if (listEl) {
      clearList(listEl);
    }
    setText(metaEl, "Fonte: " + STATUS_URL);
  }

  function renderStatus(data) {
    var stateEl = document.getElementById("brina-health-state");
    var listEl = document.getElementById("brina-health-details");
    var metaEl = document.getElementById("brina-health-meta");

    if (!data || data.schema !== 1 || !data.generated_at) {
      renderUnavailable("schema inválido");
      return;
    }

    var generatedMs = Date.parse(data.generated_at);
    var ageSeconds = isNaN(generatedMs)
      ? Infinity
      : Math.floor((Date.now() - generatedMs) / 1000);
    var isStale = !isFinite(ageSeconds) || ageSeconds > STALE_SECONDS;

    if (isStale) {
      setText(stateEl, "ATRASADO: status com mais de 15 min");
    } else if (data.healthy === true) {
      setText(stateEl, "OK: servidor saudável");
    } else {
      setText(stateEl, "ALERTA: atenção necessária");
    }

    if (listEl) {
      clearList(listEl);
      var cpu = typeof data.cpu_c === "number" ? data.cpu_c.toFixed(1) + " °C" : "—";
      addItem(listEl, "CPU", cpu);

      if (data.ssd) {
        addItem(
          listEl,
          "SSD",
          formatBytesGiB(data.ssd.free_bytes) +
            " livres (" +
            String(data.ssd.smart || "—") +
            ")"
        );
      }

      if (data.hdd) {
        var hddState = data.hdd.mounted && data.hdd.uuid_ok ? "montado" : "erro montagem";
        addItem(
          listEl,
          "HDD",
          hddState +
            ", " +
            formatBytesGiB(data.hdd.free_bytes) +
            " livres (" +
            String(data.hdd.smart || "—") +
            ")"
        );
      }

      if (data.backup) {
        var bb = data.backup.brinabooks_ok ? "OK" : "ERRO";
        var pc =
          data.backup.pcloud_verified && data.backup.pcloud_complete ? "OK" : "PENDENTE/ERRO";
        addItem(listEl, "Backups", "BrinaBooks " + bb + " | pCloud " + pc);
      }

      if (Array.isArray(data.alerts) && data.alerts.length > 0) {
        addItem(listEl, "Alertas", data.alerts.join("; "));
      }
    }

    var ageText = isFinite(ageSeconds) ? ageSeconds + "s atrás" : "idade desconhecida";
    setText(metaEl, "Atualizado: " + data.generated_at + " (" + ageText + ")");
  }

  function poll() {
    fetch(STATUS_URL, { cache: "no-store" })
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("HTTP " + resp.status);
        }
        return resp.json();
      })
      .then(renderStatus)
      .catch(function () {
        renderUnavailable("status.json indisponível");
      });
  }

  poll();
  setInterval(poll, POLL_MS);
})();
