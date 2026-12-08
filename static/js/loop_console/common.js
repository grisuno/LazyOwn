/* Loop Console shared helpers: fetch with CSRF, formatting, task pickers. */
(function () {
  "use strict";

  function token() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) {
      return meta.content;
    }
    var match = document.cookie.match(/(?:^|;\s*)LAZY_CSRF_TOKEN=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function param(name, fallback) {
    var value = new URLSearchParams(window.location.search).get(name);
    return value === null ? fallback : value;
  }

  function taskFromUrl(fallback) {
    return param("task", fallback || "");
  }

  function esc(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtTs(ts) {
    if (!ts) {
      return "";
    }
    var d = new Date(Number(ts) * 1000);
    return isNaN(d.getTime()) ? String(ts) : d.toLocaleString();
  }

  function get(url) {
    return fetch(url, { credentials: "same-origin" }).then(function (resp) {
      return resp.json().then(function (body) {
        if (!resp.ok) {
          throw new Error((body && body.error) || ("HTTP " + resp.status));
        }
        return body;
      });
    });
  }

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-XSRF-TOKEN": token() },
      body: JSON.stringify(body || {})
    }).then(function (resp) {
      return resp.json().then(function (data) {
        if (!resp.ok) {
          throw new Error((data && data.error) || ("HTTP " + resp.status));
        }
        return data;
      });
    });
  }

  function setText(id, text) {
    var el = document.getElementById(id);
    if (el) {
      el.textContent = text;
    }
  }

  function show(id, html) {
    var el = document.getElementById(id);
    if (el) {
      el.innerHTML = html;
    }
  }

  function error(id, exc) {
    var el = document.getElementById(id);
    if (el) {
      el.innerHTML = '<div class="text-danger small">' + esc(exc && exc.message ? exc.message : exc) + "</div>";
    }
  }

  function toTaskUrl(task, base) {
    return (base || "/loop/task/") + encodeURIComponent(task);
  }

  function bindTaskPicker(inputId, onPick, initial) {
    var input = document.getElementById(inputId);
    if (!input) {
      return;
    }
    input.value = initial || "";
    input.addEventListener("change", function () {
      if (input.value.trim() && typeof onPick === "function") {
        onPick(input.value.trim());
      }
    });
  }

  function sevClass(sev) {
    var value = String(sev || "").toLowerCase();
    if (value === "critical") return "danger";
    if (value === "high") return "warning";
    if (value === "medium") return "info";
    if (value === "low") return "secondary";
    return "secondary";
  }

  window.LZ = {
    token: token,
    param: param,
    taskFromUrl: taskFromUrl,
    esc: esc,
    fmtTs: fmtTs,
    get: get,
    post: post,
    setText: setText,
    show: show,
    error: error,
    toTaskUrl: toTaskUrl,
    bindTaskPicker: bindTaskPicker,
    sevClass: sevClass
  };
})();
