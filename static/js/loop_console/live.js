(function () {
  "use strict";

  var ANSI = /\u001b\[[0-9;?]*[ -\/]*[@-~]/g;
  var MAX_ENTRIES = 1500;
  var OUTPUT_GROUP_CHARS = 12000;

  var CATEGORY_LABELS = {
    model: "Model",
    command: "Commands",
    finding: "Findings",
    plan: "Plan",
    system: "System",
    output: "Output"
  };

  var KIND_CATEGORY = {
    stream: "model",
    think: "model",
    model: "model",
    reply: "model",
    script: "model",
    llm: "model",
    swan: "model",
    hebb: "model",
    "worker-llm": "model",
    tool: "command",
    result: "command",
    shell: "command",
    job: "command",
    lazymode: "command",
    "agent-tool": "command",
    "agent-turn": "command",
    round: "command",
    deterministic: "command",
    "deterministic-first": "command",
    "agent-plan": "plan",
    "agentic-single-shot": "plan",
    finding: "finding",
    verdict: "finding",
    citation: "finding",
    report: "finding",
    draft: "finding",
    status: "finding",
    apply: "finding",
    dedupe: "finding",
    coverage: "finding",
    asset: "finding",
    intent: "plan",
    goal: "plan",
    hint: "plan",
    scope: "plan",
    todo: "plan",
    brief: "plan",
    trigger: "plan",
    force: "plan",
    diff: "plan",
    continuation: "plan",
    refine: "plan",
    blindspot: "plan",
    objective: "plan",
    "lateral-scan": "plan",
    "lateral-skip": "plan",
    lateral: "plan",
    fact: "plan",
    "fact-gate": "plan",
    hypothesis: "plan",
    capability: "plan",
    dreamer: "plan",
    "write-back": "plan",
    waiting: "plan",
    triage: "finding",
    "tool-rag": "plan",
    "poll-loop": "system",
    "fail-loop": "system",
    "agent-error": "system",
    "final-round": "system",
    engine: "system",
    start: "system",
    finish: "system",
    pause: "system",
    resume: "system",
    wake: "system",
    heartbeat: "system",
    budget: "system",
    deadline: "system",
    timeout: "system",
    stalled: "system",
    kill: "system",
    guard: "system",
    intercept: "system",
    opsec: "system",
    block: "system",
    disposition: "system",
    settlement: "system",
    settle: "system",
    wrapup: "system",
    "wrap-up": "system",
    cancelled: "system",
    fallback: "system"
  };

  function esc(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function stripAnsi(text) {
    return String(text || "").replace(ANSI, "");
  }

  function highlightCode(code) {
    var keywords = /^(?:def|class|import|from|return|if|elif|else|for|while|in|not|and|or|try|except|finally|with|as|lambda|yield|raise|pass|break|continue|global|nonlocal|assert|del|is|None|True|False|await|async|function|var|let|const|new|typeof|echo|cd|curl|wget|powershell|cmd|invoke|iex)$/;
    var pattern = /(#[^\n]*|\/\/[^\n]*)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_-]*)/g;
    var out = "";
    var last = 0;
    var match;
    while ((match = pattern.exec(code))) {
      out += esc(code.slice(last, match.index));
      var token = match[0];
      if (match[1]) {
        out += '<span class="hl-comment">' + esc(token) + '</span>';
      } else if (match[2]) {
        out += '<span class="hl-string">' + esc(token) + '</span>';
      } else if (match[3]) {
        out += '<span class="hl-number">' + esc(token) + '</span>';
      } else if (match[4] && keywords.test(token)) {
        out += '<span class="hl-keyword">' + esc(token) + '</span>';
      } else {
        out += esc(token);
      }
      last = pattern.lastIndex;
    }
    return out + esc(code.slice(last));
  }

  function categoryFor(kind, fallback) {
    var key = String(kind || "");
    if (KIND_CATEGORY[key]) {
      return KIND_CATEGORY[key];
    }
    if (key.indexOf("finding") >= 0 || key.indexOf("verdict") >= 0) {
      return "finding";
    }
    if (key.indexOf("llm") >= 0 || key.indexOf("stream") >= 0) {
      return "model";
    }
    return fallback || "system";
  }

  function clockOf(ts) {
    var value = Number(ts);
    if (!value) {
      return "";
    }
    var date = new Date(value * 1000);
    return isNaN(date.getTime()) ? "" : date.toLocaleTimeString();
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) {
      node.className = cls;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function copyButton(text) {
    var button = el("button", "lc-copy", "copy");
    button.type = "button";
    button.addEventListener("click", function () {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text);
        button.textContent = "copied";
        setTimeout(function () { button.textContent = "copy"; }, 1200);
      }
    });
    return button;
  }

  function createFeed(container, options) {
    options = options || {};
    var showFilters = options.showFilters !== false;
    var maxEntries = Number(options.maxEntries || MAX_ENTRIES);
    var feed = {
      filters: { all: true },
      counts: {},
      entries: [],
      autoScroll: true,
      newWhilePaused: 0,
      activitySource: null,
      activityCursor: 0,
      activityTask: "",
      activityRetry: null,
      logTimer: null,
      logOffset: 0,
      logIdle: 0,
      logLoopId: "",
      logStatus: "",
      logBacklog: false,
      openModels: {},
      outputGroup: null,
      outputGroupChars: 0,
      logCodeLang: null,
      logCode: [],
      search: "",
      destroyed: false
    };

    container.classList.add("lc-console");
    container.innerHTML = "";

    var header = el("div", "lc-console-head");
    var title = el("div", "lc-console-title");
    var titleText = el("strong", "", options.title || "Live console");
    title.appendChild(titleText);
    var statusBadge = el("span", "lc-badge lc-badge-idle", options.status || "idle");
    title.appendChild(statusBadge);
    header.appendChild(title);
    var headRight = el("div", "lc-console-head-right");
    var taskLink = el("a", "lc-task-link", "");
    taskLink.style.display = "none";
    headRight.appendChild(taskLink);
    header.appendChild(headRight);
    container.appendChild(header);

    var toolbar = el("div", "lc-toolbar");
    var chips = el("div", "lc-chips");
    var chipRefs = {};
    if (showFilters) {
      ["all", "model", "command", "finding", "plan", "system"].forEach(function (key) {
        var chip = el("button", "lc-chip" + (key === "all" ? " is-active" : ""));
        chip.type = "button";
        chip.dataset.filter = key;
        chip.innerHTML = '<span class="lc-chip-dot lc-dot-' + key + '"></span>' +
          esc(key === "all" ? "All" : (CATEGORY_LABELS[key] || key)) +
          ' <span class="lc-chip-count">0</span>';
        chip.addEventListener("click", function () {
          if (key === "all") {
            Object.keys(feed.filters).forEach(function (other) { feed.filters[other] = false; });
            feed.filters.all = true;
            Object.keys(chipRefs).forEach(function (other) {
              chipRefs[other].classList.toggle("is-active", other === "all");
            });
          } else {
            feed.filters[key] = !feed.filters[key];
            feed.filters.all = false;
            chip.classList.toggle("is-active", feed.filters[key]);
            if (chipRefs.all) { chipRefs.all.classList.remove("is-active"); }
          }
          applyFilters();
        });
        chipRefs[key] = chip;
        chips.appendChild(chip);
      });
    }
    toolbar.appendChild(chips);

    var tools = el("div", "lc-tools");
    var search = el("input", "lc-search");
    search.type = "search";
    search.placeholder = "filter text";
    search.addEventListener("input", function () {
      feed.search = search.value.trim().toLowerCase();
      applyFilters();
    });
    tools.appendChild(search);
    var follow = el("button", "lc-follow is-active", "follow");
    follow.type = "button";
    follow.title = "auto-scroll while new output arrives";
    follow.addEventListener("click", function () {
      feed.autoScroll = !feed.autoScroll;
      follow.classList.toggle("is-active", feed.autoScroll);
      if (feed.autoScroll) { scrollToEnd(); }
    });
    tools.appendChild(follow);
    var copyAll = el("button", "lc-copy-all", "copy");
    copyAll.type = "button";
    copyAll.title = "copy the visible transcript";
    copyAll.addEventListener("click", function () {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(exportText());
        copyAll.textContent = "copied";
        setTimeout(function () { copyAll.textContent = "copy"; }, 1200);
      }
    });
    tools.appendChild(copyAll);
    var clear = el("button", "lc-clear", "clear");
    clear.type = "button";
    clear.addEventListener("click", function () {
      stream.innerHTML = "";
      feed.entries = [];
      feed.counts = {};
      feed.openModels = {};
      feed.outputGroup = null;
      feed.outputGroupChars = 0;
      feed.logCodeLang = null;
      feed.logCode = [];
      Object.keys(chipRefs).forEach(function (key) {
        var count = chipRefs[key].querySelector(".lc-chip-count");
        if (count) { count.textContent = "0"; }
      });
    });
    tools.appendChild(clear);
    toolbar.appendChild(tools);
    container.appendChild(toolbar);

    var viewport = el("div", "lc-viewport");
    var stream = el("div", "lc-stream");
    stream.setAttribute("role", "log");
    stream.setAttribute("aria-live", "polite");
    viewport.appendChild(stream);
    var jump = el("button", "lc-jump", "new output");
    jump.type = "button";
    jump.addEventListener("click", function () {
      feed.autoScroll = true;
      follow.classList.add("is-active");
      scrollToEnd();
    });
    viewport.appendChild(jump);
    container.appendChild(viewport);

    var empty = el("div", "lc-empty", options.empty || "Waiting for output.");
    stream.appendChild(empty);

    function setStatus(label, tone) {
      statusBadge.textContent = label;
      statusBadge.className = "lc-badge lc-badge-" + (tone || "idle");
      feed.logStatus = label;
    }

    function setTask(task) {
      feed.activityTask = String(task || "");
      if (feed.activityTask) {
        taskLink.style.display = "";
        taskLink.textContent = "task " + feed.activityTask;
        taskLink.href = "/loop/task/" + encodeURIComponent(feed.activityTask);
      } else {
        taskLink.style.display = "none";
      }
    }

    function nearBottom() {
      return viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 70;
    }

    function scrollToEnd() {
      viewport.scrollTop = viewport.scrollHeight;
      feed.newWhilePaused = 0;
      jump.classList.remove("is-visible");
      jump.textContent = "new output";
    }

    viewport.addEventListener("scroll", function () {
      if (nearBottom()) {
        if (!feed.autoScroll) { return; }
        feed.newWhilePaused = 0;
        jump.classList.remove("is-visible");
      }
    });

    function maybeScroll() {
      if (feed.autoScroll) {
        scrollToEnd();
      } else {
        feed.newWhilePaused += 1;
        jump.textContent = feed.newWhilePaused + " new";
        jump.classList.add("is-visible");
      }
    }

    function register(entry, category, searchText) {
      entry.dataset.category = category;
      entry.dataset.search = String(searchText || "").toLowerCase();
      feed.entries.push(entry);
      feed.counts[category] = (feed.counts[category] || 0) + 1;
      if (chipRefs[category]) {
        var count = chipRefs[category].querySelector(".lc-chip-count");
        if (count) { count.textContent = feed.counts[category]; }
      }
      if (chipRefs.all) {
        var all = chipRefs.all.querySelector(".lc-chip-count");
        if (all) { all.textContent = feed.entries.length; }
      }
      while (stream.children.length > maxEntries) {
        stream.removeChild(stream.firstChild);
      }
      applyFilter(entry);
    }

    function applyFilter(entry) {
      var category = entry.dataset.category;
      var visible = (feed.filters.all || feed.filters[category]) &&
        (!feed.search || entry.dataset.search.indexOf(feed.search) >= 0);
      entry.classList.toggle("is-hidden", !visible);
    }

    function applyFilters() {
      feed.entries.forEach(applyFilter);
    }

    function entryShell(category, kind, worker, ts) {
      var entry = el("div", "lc-entry lc-cat-" + category);
      entry.dataset.kind = String(kind || "");
      var head = el("div", "lc-entry-head");
      head.appendChild(el("span", "lc-kind lc-kind-" + category, String(kind || category).toUpperCase()));
      if (worker) { head.appendChild(el("span", "lc-worker", worker)); }
      var time = clockOf(ts);
      if (time) { head.appendChild(el("span", "lc-ts", time)); }
      entry.appendChild(head);
      return entry;
    }

    function pushEntry(category, kind, worker, ts, bodyNode, searchText) {
      if (empty.parentNode) { empty.parentNode.removeChild(empty); }
      var entry = entryShell(category, kind, worker, ts);
      if (bodyNode) { entry.appendChild(bodyNode); }
      stream.appendChild(entry);
      register(entry, category, searchText);
      maybeScroll();
      return entry;
    }

    function appendActivity(record) {
      if (!record || typeof record !== "object") { return; }
      var kind = String(record.kind || "event");
      var worker = String(record.worker || "");
      var text = stripAnsi(record.text || "");
      var intent = record.intent_id ? " #" + record.intent_id : "";
      var category = categoryFor(kind);
      var key = worker + ":" + (record.intent_id || 0) + ":" + kind;

      if (kind === "stream" || kind === "think") {
        var bubble = feed.openModels[key];
        if (!bubble || !bubble.entry.isConnected) {
          var body = el("div", "lc-model-body");
          var textNode = el("div", kind === "think" ? "lc-model-text lc-think-text" : "lc-model-text");
          var caret = el("span", kind === "think" ? "lc-caret lc-caret-think" : "lc-caret");
          textNode.appendChild(caret);
          body.appendChild(textNode);
          var entry = pushEntry("model", kind, worker + intent, record.ts, body, text);
          bubble = { entry: entry, textNode: textNode, caret: caret };
          feed.openModels[key] = bubble;
        }
        bubble.caret.insertAdjacentText("beforebegin", text);
        bubble.entry.dataset.search += " " + text.toLowerCase();
        maybeScroll();
        return;
      }

      if (kind === "model") {
        var modelPrefix = worker + ":" + (record.intent_id || 0) + ":";
        Object.keys(feed.openModels).forEach(function (openKey) {
          if (openKey.indexOf(modelPrefix) === 0) { closeModel(openKey); }
        });
        closeModel(key);
        var modelBody = el("div", "lc-model-body");
        modelBody.appendChild(el("div", "lc-model-text", text));
        pushEntry("model", "model", worker + intent, record.ts, modelBody, text);
        return;
      }

      if (kind === "script") {
        var scriptData = record.data && typeof record.data === "object" ? record.data : {};
        var codeText = String(scriptData.script || text || "");
        var lang = String(record.lang || scriptData.lang || "python");
        var scriptWrap = el("div", "lc-script");
        var scriptHead = el("div", "lc-script-head", "script · " + lang);
        scriptHead.appendChild(copyButton(codeText));
        var codePre = el("pre", "lc-code");
        var codeEl = el("code", "lc-code-" + lang);
        if (record.html) {
          codeEl.innerHTML = String(record.html);
        } else {
          codeEl.innerHTML = highlightCode(codeText);
        }
        codePre.appendChild(codeEl);
        scriptWrap.appendChild(scriptHead);
        scriptWrap.appendChild(codePre);
        pushEntry("model", "script", worker + intent, record.ts, scriptWrap, codeText);
        return;
      }

      if (worker) {
        Object.keys(feed.openModels).forEach(function (openKey) {
          if (openKey.indexOf(worker + ":") === 0) { closeModel(openKey); }
        });
      }

      if (kind === "reply") {
        Object.keys(feed.openModels).forEach(closeModel);
        pushEntry("model", "reply", worker, record.ts, el("div", "lc-meta-line", text), text);
        return;
      }

      if (kind === "llm" || kind === "worker-llm") {
        var llmBody = el("div", "lc-meta-line", text);
        pushEntry("model", kind, worker + intent, record.ts, llmBody, text);
        return;
      }

      if (category === "command") {
        if (kind === "tool" || kind === "shell" || kind === "job" || kind === "lazymode") {
          var cmd = el("div", "lc-command");
          var prompt = el("span", "lc-prompt", "$");
          var code = el("code", "", text);
          cmd.appendChild(prompt);
          cmd.appendChild(code);
          cmd.appendChild(copyButton(text));
          pushEntry("command", kind, worker + intent, record.ts, cmd, text);
        } else {
          var out = el("div", "lc-output", text);
          pushEntry("command", kind, worker + intent, record.ts, out, text);
        }
        return;
      }

      if (category === "finding") {
        var finding = el("div", "lc-finding");
        finding.appendChild(el("div", "lc-finding-text", text));
        pushEntry("finding", kind, worker + intent, record.ts, finding, text);
        return;
      }

      if (category === "plan") {
        pushEntry("plan", kind, worker + intent, record.ts, el("div", "lc-meta-line", text), text);
        return;
      }

      pushEntry("system", kind, worker + intent, record.ts, el("div", "lc-meta-line", text), text);
    }

    function closeModel(key) {
      var bubble = feed.openModels[key];
      if (!bubble) { return; }
      if (bubble.caret && bubble.caret.parentNode) { bubble.caret.parentNode.removeChild(bubble.caret); }
      bubble.entry.classList.remove("is-streaming");
      delete feed.openModels[key];
    }

    function classifyLogLine(line) {
      var text = stripAnsi(line);
      var trimmed = text.trim();
      if (!trimmed) { return null; }
      if (/^\[preflight\]/i.test(trimmed)) { return { category: "system", kind: "preflight", text: trimmed }; }
      if (/^\[\+\]/.test(trimmed)) { return { category: "system", kind: "info", text: trimmed }; }
      if (/^\[~\]|^\[!\]/.test(trimmed)) { return { category: "system", kind: "warn", text: trimmed }; }
      if (/^\[-\]|^\[X\]/.test(trimmed)) { return { category: "system", kind: "error", text: trimmed }; }
      if (/^\[\*\]|^\[OK\]/.test(trimmed)) { return { category: "system", kind: "status", text: trimmed }; }
      if (/^\$ /.test(trimmed)) { return { category: "command", kind: "command", text: trimmed.slice(2) }; }
      if (/^(task|\[task\])/.test(trimmed)) { return { category: "plan", kind: "task", text: trimmed }; }
      return { category: "output", kind: "output", text: text };
    }

    function flushLogCode() {
      if (feed.logCodeLang === null) { return; }
      var code = feed.logCode.join("");
      feed.logCodeLang = null;
      feed.logCode = [];
      if (!code) { return; }
      var block = el("code", "loop-log-code");
      block.innerHTML = highlightCode(code);
      var wrap = el("div", "lc-output");
      wrap.appendChild(block);
      feed.outputGroup = null;
      feed.outputGroupChars = 0;
      pushEntry("output", "code", "shell", 0, wrap, code);
    }

    function appendLogChunk(chunk) {
      var clean = stripAnsi(chunk).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
      var lines = clean.split("\n");
      var searchable = (feed.logTail || "") + clean;
      feed.logTail = searchable.slice(-240);
      var taskMatch = /task\s+([A-Za-z0-9_-]{2,64})\s+ready/i.exec(searchable) ||
        /resuming\s+task\s+([A-Za-z0-9_-]{2,64})/i.exec(searchable);
      if (taskMatch && !feed.activityTask) {
        setTask(taskMatch[1]);
        if (typeof options.onTask === "function") { options.onTask(taskMatch[1]); }
        attachActivity(taskMatch[1]);
      }
      lines.forEach(function (line) {
        var fence = /^```([A-Za-z0-9_+-]*)\s*$/.exec(line.trim());
        if (feed.logCodeLang !== null) {
          if (fence && !fence[1]) {
            flushLogCode();
            return;
          }
          feed.logCode.push(line + "\n");
          return;
        }
        if (fence) {
          feed.logCodeLang = fence[1] || "text";
          feed.logCode = [];
          return;
        }
        var parsed = classifyLogLine(line);
        if (!parsed) { return; }
        if (parsed.category === "output") {
          appendOutputLine(parsed.text);
          return;
        }
        feed.outputGroup = null;
        feed.outputGroupChars = 0;
        if (parsed.category === "command") {
          var cmd = el("div", "lc-command");
          cmd.appendChild(el("span", "lc-prompt", "$"));
          cmd.appendChild(el("code", "", parsed.text));
          cmd.appendChild(copyButton(parsed.text));
          pushEntry("command", parsed.kind, "shell", 0, cmd, parsed.text);
          return;
        }
        var cls = "lc-log lc-log-" + parsed.kind;
        pushEntry(parsed.category === "system" ? "system" : parsed.category,
          parsed.kind, "lazyown", 0, el("div", cls, parsed.text), parsed.text);
      });
    }

    function appendOutputLine(line) {
      if (!feed.outputGroup || !feed.outputGroup.isConnected || feed.outputGroupChars > OUTPUT_GROUP_CHARS) {
        var pre = el("pre", "lc-output");
        var entry = pushEntry("output", "output", "shell", 0, pre, line);
        feed.outputGroup = pre;
        feed.outputGroupChars = 0;
        feed.outputEntry = entry;
      }
      feed.outputGroup.textContent += (feed.outputGroup.textContent ? "\n" : "") + line;
      feed.outputGroupChars += line.length;
      if (feed.outputEntry) {
        feed.outputEntry.dataset.search += " " + line.toLowerCase();
      }
      maybeScroll();
    }

    function attachActivity(task) {
      if (feed.destroyed || !task) { return; }
      task = String(task);
      if (feed.activityTask === task && feed.activitySource) { return; }
      if (feed.activityTask && feed.activityTask !== task) { feed.activityCursor = 0; }
      detachActivity();
      feed.activityTask = task;
      setTask(task);
      connectActivity();
    }

    function connectActivity() {
      if (feed.destroyed || !feed.activityTask) { return; }
      var url = "/api/loop_broadcast/stream?task=" + encodeURIComponent(feed.activityTask) +
        "&cursor=" + feed.activityCursor + "&interval=0.5&seconds=900";
      feed.activitySource = new EventSource(url);
      feed.activitySource.onmessage = function (event) {
        if (event.lastEventId) { feed.activityCursor = Number(event.lastEventId) || feed.activityCursor; }
        try {
          appendActivity(JSON.parse(event.data));
        } catch (err) {
          return;
        }
      };
      feed.activitySource.onerror = function () {
        if (feed.activitySource) { feed.activitySource.close(); }
        feed.activitySource = null;
        if (!feed.destroyed) {
          feed.activityRetry = setTimeout(connectActivity, 2500);
        }
      };
    }

    function detachActivity() {
      if (feed.activitySource) { feed.activitySource.close(); }
      feed.activitySource = null;
      if (feed.activityRetry) { clearTimeout(feed.activityRetry); }
      feed.activityRetry = null;
    }

    function attachLoopLog(loopId) {
      if (feed.destroyed || !loopId) { return; }
      var switched = feed.logLoopId && feed.logLoopId !== loopId;
      detachLoopLog();
      if (switched) {
        detachActivity();
        feed.activityTask = "";
        feed.activityCursor = 0;
        setTask("");
      }
      feed.logLoopId = loopId;
      feed.logOffset = 0;
      feed.logIdle = 0;
      feed.logTail = "";
      feed.logBacklog = false;
      feed.logCodeLang = null;
      feed.logCode = [];
      setStatus("running", "running");
      scheduleLogPoll(0);
      refreshLoopStatus(loopId);
    }

    function scheduleLogPoll(delay) {
      if (feed.destroyed || !feed.logLoopId) { return; }
      if (feed.logTimer) { clearTimeout(feed.logTimer); }
      feed.logTimer = setTimeout(pollLog, delay);
    }

    function detachLoopLog() {
      if (feed.logTimer) { clearTimeout(feed.logTimer); }
      feed.logTimer = null;
      feed.logLoopId = "";
    }

    function pollLog() {
      if (feed.destroyed || !feed.logLoopId) { return; }
      var loopId = feed.logLoopId;
      LZ.get("/api/loops/" + encodeURIComponent(loopId) + "/log?offset=" + feed.logOffset)
        .then(function (data) {
          if (feed.logLoopId !== loopId) { return; }
          feed.logOffset = Number(data.offset || feed.logOffset);
          var backlog = false;
          if (data.chunk) {
            feed.logIdle = 0;
            appendLogChunk(data.chunk);
            backlog = Number(data.offset || 0) < Number(data.size || 0);
          } else {
            feed.logIdle += 1;
          }
          feed.logBacklog = backlog;
          if (feed.logIdle && feed.logIdle % 6 === 0) { refreshLoopStatus(loopId); }
          if (feed.logIdle > 20 && feed.logStatus !== "running" && feed.logStatus !== "stopping") {
            detachLoopLog();
            Object.keys(feed.openModels).forEach(closeModel);
            return;
          }
          scheduleLogPoll(backlog ? 0 : 900);
        })
        .catch(function () {
          feed.logIdle += 1;
          scheduleLogPoll(900);
        });
    }

    function refreshLoopStatus(loopId) {
      LZ.get("/api/loops").then(function (data) {
        var record = (data.loops || []).filter(function (row) { return row.id === loopId; })[0];
        if (!record) { return; }
        var status = String(record.status || "unknown");
        var tone = status === "running" ? "running" :
          (status === "finished" ? "done" : (status === "failed" ? "error" : "warn"));
        setStatus(status, tone);
        if (status !== "running" && status !== "stopping" && !feed.logBacklog && feed.logIdle > 3) {
          detachLoopLog();
        }
      }).catch(function () {});
    }

    function exportText() {
      return feed.entries.map(function (entry) {
        var kind = entry.querySelector(".lc-kind");
        var body = entry.querySelector(".lc-model-text, .lc-output, .lc-meta-line, .lc-finding-text, code");
        return "[" + (kind ? kind.textContent : "") + "] " + (body ? body.textContent : "");
      }).join("\n");
    }

    function destroy() {
      feed.destroyed = true;
      detachActivity();
      detachLoopLog();
    }

    return {
      appendActivity: appendActivity,
      appendLog: appendLogChunk,
      attachActivity: attachActivity,
      attachLoopLog: attachLoopLog,
      detachActivity: detachActivity,
      detachLoopLog: detachLoopLog,
      setStatus: setStatus,
      setTask: setTask,
      scrollToEnd: scrollToEnd,
      exportText: exportText,
      destroy: destroy
    };
  }

  window.LZLive = {
    createFeed: createFeed,
    stripAnsi: stripAnsi,
    categoryFor: categoryFor,
    esc: esc
  };
})();
