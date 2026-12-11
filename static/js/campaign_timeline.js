(function () {
    "use strict";

    var root = document.getElementById("ct-root");
    if (!root) return;

    var SVG_NS = "http://www.w3.org/2000/svg";
    var LANE_HEIGHT = 26;
    var MARGIN = { top: 24, right: 24, bottom: 30, left: 124 };
    var MAX_EVENTS = 5000;
    var DETAIL_DEBOUNCE_MS = 90;
    var DETAIL_PLAY_INTERVAL_MS = 250;
    var MIN_TICK_MS = 16;
    var PLAY_STEP_MS = 600;
    var TOAST_MS = 4500;
    var TOAST_KINDS = {
        shell: ["First Blood", "danger"],
        exploit: ["Exploit outcome", "danger"],
        deny: ["Guard blocked", "warn"],
        lateral: ["Lateral move", "warn"]
    };
    var ACCESS_GROUPS = ["owned", "exploited", "lateral"];
    var urls = {
        events: root.dataset.eventsUrl,
        stream: root.dataset.streamUrl,
        diff: root.dataset.diffUrl,
        graph: root.dataset.graphUrl,
        status: root.dataset.statusUrl,
        manifest: root.dataset.manifestUrl,
        oracle: root.dataset.oracleUrl
    };

    function byId(id) {
        return document.getElementById(id);
    }

    var dom = {
        play: byId("ct-play"),
        speed: byId("ct-speed"),
        live: byId("ct-live"),
        host: byId("ct-host"),
        kind: byId("ct-kind"),
        clock: byId("ct-clock"),
        narrator: byId("ct-narrator"),
        tip: byId("ct-playhead-tip"),
        sealed: byId("ct-sealed"),
        scrub: byId("ct-scrub"),
        count: byId("ct-count"),
        timeline: byId("ct-timeline"),
        graph: byId("ct-graph"),
        diff: byId("ct-diff"),
        attack: byId("ct-attack"),
        story: byId("ct-story"),
        drawer: byId("ct-drawer"),
        drawerTitle: byId("ct-drawer-title"),
        drawerBody: byId("ct-drawer-body"),
        drawerClose: byId("ct-drawer-close"),
        toasts: byId("ct-toasts")
    };

    var state = {
        events: [],
        bySeq: Object.create(null),
        hostSet: Object.create(null),
        kindSet: Object.create(null),
        filtersDirty: false,
        visible: [],
        lanes: [],
        laneOf: Object.create(null),
        playhead: 0,
        playing: false,
        speed: 1,
        live: true,
        source: null,
        timer: null,
        renderPending: false,
        followPending: false,
        lastSeq: 0,
        domain: { min: 0, max: 1 },
        width: 800,
        pins: [],
        playheadLine: null,
        detailSeq: 0,
        detailTimer: null,
        lastDetailsAt: 0,
        attackCounts: Object.create(null),
        attackCursor: -1,
        graphNetwork: null,
        graphNodes: null,
        graphEdges: null,
        graphCount: 0,
        digests: [],
        oracle: null
    };

    function fetchJson(url) {
        return fetch(url, { credentials: "same-origin" }).then(function (response) {
            if (!response.ok) throw new Error("HTTP " + response.status);
            return response.json();
        });
    }

    function formatTime(ts) {
        if (!ts) return "--";
        return new Date(ts * 1000).toISOString().replace("T", " ").slice(0, 19);
    }

    function textNode(tag, value, className) {
        var node = document.createElement(tag);
        if (className) node.className = className;
        node.textContent = value === undefined || value === null ? "" : String(value);
        return node;
    }

    function svgNode(tag, attrs) {
        var node = document.createElementNS(SVG_NS, tag);
        Object.keys(attrs).forEach(function (key) {
            node.setAttribute(key, String(attrs[key]));
        });
        return node;
    }

    function classToken(value) {
        var token = String(value || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-");
        return token || "default";
    }

    function fillSelect(select, values) {
        var current = select.value;
        while (select.options.length > 1) select.remove(1);
        values.forEach(function (value) {
            var option = document.createElement("option");
            option.value = value;
            option.textContent = value;
            select.appendChild(option);
        });
        if (values.indexOf(current) !== -1) select.value = current;
    }

    function populateFilters() {
        fillSelect(dom.host, Object.keys(state.hostSet).sort());
        fillSelect(dom.kind, Object.keys(state.kindSet).sort());
        state.filtersDirty = false;
    }

    function scheduleRender() {
        if (state.renderPending) return;
        state.renderPending = true;
        window.requestAnimationFrame(function () {
            state.renderPending = false;
            applyFilters();
            if (state.filtersDirty) populateFilters();
            renderTimeline();
            if (state.followPending) {
                state.followPending = false;
                setPlayhead(state.visible.length - 1);
            }
        });
    }

    function appendEvents(rows, announce) {
        var follow = state.live && state.playhead >= state.visible.length - 1;
        var added = 0;
        (rows || []).forEach(function (row) {
            var seq = Number(row.seq);
            if (!seq || state.bySeq[seq]) return;
            state.bySeq[seq] = true;
            state.events.push(row);
            state.lastSeq = Math.max(state.lastSeq, seq);
            if (row.host && !state.hostSet[row.host]) {
                state.hostSet[row.host] = true;
                state.filtersDirty = true;
            }
            if (row.kind && !state.kindSet[row.kind]) {
                state.kindSet[row.kind] = true;
                state.filtersDirty = true;
            }
            added += 1;
            if (announce) maybeToast(row);
        });
        if (!added) return;
        state.followPending = state.followPending || follow;
        scheduleRender();
    }

    function applyFilters() {
        var host = dom.host.value;
        var kind = dom.kind.value;
        state.visible = state.events
            .filter(function (event) {
                if (host && event.host !== host) return false;
                if (kind && event.kind !== kind) return false;
                return true;
            })
            .sort(function (left, right) {
                return (left.ts - right.ts) || (left.seq - right.seq);
            });
        dom.scrub.max = String(Math.max(0, state.visible.length - 1));
        dom.count.textContent = state.visible.length + " / " + state.events.length + " events";
        if (state.playhead > state.visible.length - 1) state.playhead = Math.max(0, state.visible.length - 1);
    }

    function buildLanes() {
        var seen = Object.create(null);
        var lanes = [];
        state.visible.forEach(function (event) {
            var lane = event.host || "(campaign)";
            if (!seen[lane]) {
                seen[lane] = true;
                lanes.push(lane);
            }
        });
        state.lanes = lanes.sort();
        state.laneOf = Object.create(null);
        state.lanes.forEach(function (lane, index) {
            state.laneOf[lane] = index;
        });
    }

    function xScale(ts) {
        var span = state.domain.max - state.domain.min || 1;
        var inner = Math.max(80, state.width - MARGIN.left - MARGIN.right);
        return MARGIN.left + ((ts - state.domain.min) / span) * inner;
    }

    function renderTimeline() {
        buildLanes();
        dom.timeline.replaceChildren();
        state.pins = [];
        state.playheadLine = null;
        state.attackCounts = Object.create(null);
        state.attackCursor = -1;
        if (!state.visible.length) {
            state.width = Math.max(640, dom.timeline.clientWidth || 640);
            var empty = svgNode("text", { x: 20, y: 60, class: "ct-axis-label" });
            empty.textContent = "No campaign events yet. Run lazy_campaign sync or start a loop.";
            dom.timeline.appendChild(empty);
            return;
        }
        var first = state.visible[0].ts;
        var last = state.visible[state.visible.length - 1].ts;
        state.domain = { min: first, max: last === first ? first + 1 : last };
        state.width = Math.max(640, dom.timeline.clientWidth || dom.timeline.parentNode.clientWidth || 640);
        var height = MARGIN.top + MARGIN.bottom + Math.max(1, state.lanes.length) * LANE_HEIGHT;
        dom.timeline.setAttribute("viewBox", "0 0 " + state.width + " " + height);
        dom.timeline.setAttribute("height", String(height));

        state.lanes.forEach(function (lane, index) {
            var y = MARGIN.top + index * LANE_HEIGHT + LANE_HEIGHT / 2;
            var label = svgNode("text", { x: 8, y: y + 3, class: "ct-lane-label" });
            label.textContent = lane.length > 18 ? lane.slice(0, 17) + "…" : lane;
            dom.timeline.appendChild(label);
            dom.timeline.appendChild(
                svgNode("line", {
                    x1: MARGIN.left, y1: y, x2: state.width - MARGIN.right, y2: y, class: "ct-grid-line"
                })
            );
        });

        for (var tick = 0; tick <= 4; tick += 1) {
            var ts = state.domain.min + ((state.domain.max - state.domain.min) * tick) / 4;
            var x = xScale(ts);
            dom.timeline.appendChild(
                svgNode("line", {
                    x1: x, y1: MARGIN.top - 8, x2: x, y2: height - MARGIN.bottom + 6, class: "ct-axis-line"
                })
            );
            var axis = svgNode("text", { x: x, y: height - 8, class: "ct-axis-label", "text-anchor": "middle" });
            axis.textContent = formatTime(ts).slice(11);
            dom.timeline.appendChild(axis);
        }

        state.visible.forEach(function (event, index) {
            var lane = state.laneOf[event.host || "(campaign)"];
            var y = MARGIN.top + lane * LANE_HEIGHT + LANE_HEIGHT / 2;
            var pin = svgNode("circle", {
                cx: xScale(event.ts),
                cy: y,
                r: 4,
                class: "ct-pin ct-kind-" + classToken(event.kind)
            });
            var title = document.createElementNS(SVG_NS, "title");
            title.textContent = [event.kind, event.title, event.host].filter(Boolean).join(" · ");
            pin.appendChild(title);
            pin.addEventListener("click", function () {
                pause();
                setPlayhead(index);
                openDrawer(index);
            });
            dom.timeline.appendChild(pin);
            state.pins.push(pin);
        });

        state.playheadLine = svgNode("line", {
            x1: MARGIN.left,
            y1: MARGIN.top - 10,
            x2: MARGIN.left,
            y2: height - MARGIN.bottom + 8,
            class: "ct-playhead"
        });
        dom.timeline.appendChild(state.playheadLine);
        updatePlayhead();
    }

    function updatePlayhead() {
        var event = state.visible[state.playhead];
        dom.scrub.value = String(state.playhead);
        dom.clock.textContent = event ? formatTime(event.ts) : "--";
        var x = event ? xScale(event.ts) : state.width - MARGIN.right;
        if (state.playheadLine) {
            state.playheadLine.setAttribute("x1", x);
            state.playheadLine.setAttribute("x2", x);
        }
        state.pins.forEach(function (pin, index) {
            pin.classList.toggle("ct-past", index <= state.playhead);
        });
        updateNarrator(event);
        updatePlayheadTip(event, x);
        if (!dom.drawer.hidden && event) openDrawer(state.playhead);
        scheduleDetails();
    }

    function updateNarrator(event) {
        if (!event) {
            dom.narrator.textContent = "Timeline idle.";
            dom.narrator.className = "ct-narrator";
            return;
        }
        dom.narrator.textContent = formatTime(event.ts) + "  " + storyLine(event);
        var hot = event.guard === "deny" || event.kind === "shell" || event.kind === "exploit";
        dom.narrator.className = "ct-narrator" + (hot ? " ct-narrator-hot" : "");
    }

    function tipLines(event) {
        var lines = [];
        if (event.severity) lines.push("severity: " + event.severity);
        if (event.command) lines.push(event.command);
        var access = ["shell", "exploit", "lateral", "exfil"].indexOf(event.kind) !== -1;
        if (event.success || access) lines.push("success: " + (event.success ? "yes" : "no"));
        return lines;
    }

    function updatePlayheadTip(event, x) {
        if (!event || !dom.drawer.hidden) {
            dom.tip.hidden = true;
            return;
        }
        dom.tip.replaceChildren();
        dom.tip.appendChild(textNode("strong", (event.kind || "event") + (event.phase ? " · " + event.phase : "")));
        tipLines(event).forEach(function (line) {
            if (line === event.command) dom.tip.appendChild(textNode("code", line));
            else dom.tip.appendChild(textNode("div", line));
        });
        var pct = Math.max(2, Math.min(98, (x / state.width) * 100));
        dom.tip.style.left = pct + "%";
        dom.tip.hidden = false;
    }

    function setPlayhead(index) {
        var next = Math.max(0, Math.min(state.visible.length - 1, Number(index) || 0));
        if (next === state.playhead) {
            updatePlayhead();
            return;
        }
        state.playhead = next;
        updatePlayhead();
    }

    function scheduleDetails() {
        if (state.detailTimer) clearTimeout(state.detailTimer);
        var delay = DETAIL_DEBOUNCE_MS;
        var since = Date.now() - state.lastDetailsAt;
        if (state.playing && since < DETAIL_PLAY_INTERVAL_MS) {
            delay = Math.max(delay, DETAIL_PLAY_INTERVAL_MS - since);
        }
        state.detailTimer = setTimeout(function () {
            state.lastDetailsAt = Date.now();
            renderAttack();
            renderStory();
            var event = state.visible[state.playhead];
            if (!event) return;
            state.detailSeq += 1;
            loadDiff(event.ts);
            loadGraph(event.ts);
        }, delay);
    }

    function renderDiff(frames) {
        dom.diff.replaceChildren();
        if (!frames.length) {
            dom.diff.appendChild(textNode("li", "no world changes yet", "ct-muted"));
            return;
        }
        frames.slice(-20).reverse().forEach(function (frame) {
            var suffix = frame.port ? ":" + frame.port : "";
            dom.diff.appendChild(textNode("li", frame.kind + " " + frame.ip + suffix));
        });
    }

    function loadDiff(ts) {
        var token = state.detailSeq;
        fetchJson(urls.diff + "?ts=" + encodeURIComponent(ts))
            .then(function (data) {
                if (token !== state.detailSeq) return;
                renderDiff(data.frames || []);
            })
            .catch(function () {
                if (token !== state.detailSeq) return;
                dom.diff.replaceChildren(textNode("li", "world diff unavailable", "ct-muted"));
            });
    }

    function ensureGraph() {
        if (state.graphNetwork || !(window.vis && window.vis.Network)) return;
        state.graphNodes = new window.vis.DataSet([]);
        state.graphEdges = new window.vis.DataSet([]);
        dom.graph.replaceChildren();
        state.graphNetwork = new window.vis.Network(
            dom.graph,
            { nodes: state.graphNodes, edges: state.graphEdges },
            {
                physics: false,
                interaction: { hover: true },
                nodes: { shape: "dot", size: 12, font: { color: "#c9d1d9", size: 10 } },
                edges: { arrows: "to", color: { color: "#2ea04355" }, font: { color: "#8b949e", size: 8 } },
                groups: {
                    owned: { color: { background: "#ff5555", border: "#ff5555" } },
                    exploited: { color: { background: "#ffbf00", border: "#ffbf00" } },
                    lateral: { color: { background: "#d2a8ff", border: "#d2a8ff" } },
                    new: { color: { background: "#56d364", border: "#56d364" } },
                    host: { color: { background: "#00ff9c", border: "#00ff9c" } }
                }
            }
        );
    }

    function renderGraph(data) {
        var nodes = data.nodes || [];
        var edges = data.edges || [];
        if (!nodes.length) {
            if (state.graphNetwork) {
                state.graphNetwork.destroy();
                state.graphNetwork = null;
            }
            state.graphCount = 0;
            dom.graph.replaceChildren(textNode("div", "no world state at this instant", "ct-graph-empty"));
            return;
        }
        if (window.vis && window.vis.Network) {
            ensureGraph();
            var changed = state.graphCount !== nodes.length;
            state.graphCount = nodes.length;
            state.graphNodes.clear();
            state.graphEdges.clear();
            state.graphNodes.add(nodes);
            state.graphEdges.add(edges);
            if (changed) state.graphNetwork.fit({ animation: true });
            return;
        }
        dom.graph.replaceChildren();
        nodes.slice(0, 40).forEach(function (node) {
            dom.graph.appendChild(textNode("div", node.label, "ct-muted"));
        });
    }

    function loadGraph(ts) {
        var token = state.detailSeq;
        fetchJson(urls.graph + "?ts=" + encodeURIComponent(ts))
            .then(function (data) {
                if (token !== state.detailSeq) return;
                renderGraph(data);
            })
            .catch(function () {
                if (token !== state.detailSeq) return;
                dom.graph.replaceChildren(textNode("div", "graph unavailable", "ct-muted"));
            });
    }

    function updateAttackCounts() {
        if (state.playhead < state.attackCursor) {
            state.attackCounts = Object.create(null);
            state.attackCursor = -1;
        }
        for (var index = state.attackCursor + 1; index <= state.playhead; index += 1) {
            var event = state.visible[index];
            var id = event && event.mitre_id;
            if (id) state.attackCounts[id] = (state.attackCounts[id] || 0) + 1;
        }
        state.attackCursor = state.playhead;
    }

    function renderAttack() {
        updateAttackCounts();
        dom.attack.replaceChildren();
        var ids = Object.keys(state.attackCounts).sort();
        if (!ids.length) {
            dom.attack.appendChild(textNode("span", "no ATT&CK techniques yet", "ct-muted"));
            return;
        }
        ids.forEach(function (id) {
            var count = state.attackCounts[id];
            var cell = textNode("span", id + " ×" + count, "ct-tech");
            cell.dataset.level = count >= 3 ? "hot" : count === 2 ? "warm" : "cold";
            dom.attack.appendChild(cell);
        });
    }

    function storyLine(event) {
        var task = event.task_id ? "[" + event.task_id + "] " : "";
        if (event.kind === "deviation") return task + "plan changed: " + (event.text || event.title || "");
        if (event.kind === "decision") {
            var reason = event.text ? " (" + event.text + ")" : "";
            return task + "decision: " + (event.title || "") + reason;
        }
        if (event.guard === "deny") return task + "guard denied: " + (event.title || event.command || "");
        if (event.kind === "guard") return task + "guard " + (event.guard || "") + ": " + (event.title || "");
        if (event.success && (event.kind === "shell" || event.kind === "exploit")) {
            return task + event.kind + ": " + (event.title || "") + " @ " + (event.host || "");
        }
        return task + (event.title || event.kind || "");
    }

    function digestFor(task, ts) {
        var best = null;
        state.digests.forEach(function (row) {
            if (row.task_id !== task) return;
            if (row.ts && row.ts > ts) return;
            if (!best || row.ts > best.ts) best = row;
        });
        return best;
    }

    function renderStory() {
        dom.story.replaceChildren();
        var windowEvents = state.visible.slice(Math.max(0, state.playhead - 9), state.playhead + 1);
        if (!windowEvents.length) {
            dom.story.appendChild(textNode("li", "no narrative yet", "ct-muted"));
            return;
        }
        var seenTask = Object.create(null);
        windowEvents.forEach(function (event) {
            if (event.task_id && !seenTask[event.task_id]) {
                seenTask[event.task_id] = true;
                var digest = digestFor(event.task_id, event.ts);
                if (digest) dom.story.appendChild(textNode("li", "round digest: " + digest.path, "ct-muted"));
            }
            dom.story.appendChild(textNode("li", storyLine(event)));
        });
        if (state.playing) dom.story.scrollTop = dom.story.scrollHeight;
    }

    function drawerRow(term, value, asCode) {
        var dt = textNode("dt", term);
        var dd = document.createElement("dd");
        if (asCode) {
            dd.appendChild(textNode("code", value));
        } else {
            dd.textContent = value;
        }
        return [dt, dd];
    }

    function openDrawer(index) {
        var event = state.visible[index];
        if (!event) return;
        dom.drawerTitle.textContent = event.title || event.kind || "Event";
        dom.drawerBody.replaceChildren();
        var rows = [
            ["time", formatTime(event.ts)],
            ["host", event.host || "-"],
            ["task", event.task_id || "-"],
            ["kind", event.kind || "-"],
            ["phase", event.phase || "-"],
            ["severity", event.severity || "-"],
            ["confidence", event.confidence ? String(event.confidence) : "-"],
            ["detection", event.detection_prob ? String(event.detection_prob) : "-"],
            ["mitre", event.mitre_id || "-"],
            ["cve", event.cve || "-"],
            ["guard", event.guard || "-"],
            ["success", event.success ? "yes" : "no"],
            ["command", event.command || "-", true],
            ["detail", event.text || "-"],
            ["output", event.output_ref || "-", true],
            ["artifacts", (event.artifacts || []).join("\n") || "-"],
            ["source", event.source || "-"]
        ];
        rows.forEach(function (row) {
            drawerRow(row[0], row[1], row[2]).forEach(function (node) {
                dom.drawerBody.appendChild(node);
            });
        });
        Object.keys(event.metadata || {}).sort().forEach(function (key) {
            drawerRow("meta." + key, event.metadata[key]).forEach(function (node) {
                dom.drawerBody.appendChild(node);
            });
        });
        if (state.oracle && (event.kind === "decision" || event.kind === "trace")) {
            if (state.oracle.epsilon !== null) {
                drawerRow("oracle.epsilon", state.oracle.epsilon).forEach(function (node) {
                    dom.drawerBody.appendChild(node);
                });
            }
            state.oracle.contexts.slice(0, 6).forEach(function (row) {
                var text = row.actions.slice(0, 6).map(function (pair) {
                    return pair[0] + "=" + pair[1];
                }).join(", ");
                drawerRow("oracle." + row.context, text).forEach(function (node) {
                    dom.drawerBody.appendChild(node);
                });
            });
        }
        dom.drawer.hidden = false;
        dom.tip.hidden = true;
    }

    function closeDrawer() {
        dom.drawer.hidden = true;
    }

    function showToast(message, tone) {
        var toast = textNode("div", message, "ct-toast ct-toast-" + (tone || "info"));
        dom.toasts.appendChild(toast);
        setTimeout(function () {
            if (toast.parentNode) toast.parentNode.removeChild(toast);
        }, TOAST_MS);
    }

    function maybeToast(event) {
        var key = event.guard === "deny" ? "deny" : classToken(event.kind);
        var spec = TOAST_KINDS[key] || TOAST_KINDS[classToken(event.kind)];
        if (!spec) return;
        var detail = event.guard === "deny" ? event.title : event.host || event.title;
        showToast(spec[0] + (detail ? ": " + detail : ""), spec[1]);
    }

    function tick() {
        if (!state.playing) return;
        if (state.playhead >= state.visible.length - 1) {
            if (!state.live) {
                pause();
                return;
            }
            state.timer = setTimeout(tick, Math.max(MIN_TICK_MS, PLAY_STEP_MS / state.speed));
            return;
        }
        setPlayhead(state.playhead + 1);
        state.timer = setTimeout(tick, Math.max(MIN_TICK_MS, PLAY_STEP_MS / state.speed));
    }

    function play() {
        if (state.playing || !state.visible.length) return;
        if (state.playhead >= state.visible.length - 1) setPlayhead(0);
        state.playing = true;
        dom.play.textContent = "❚❚";
        tick();
    }

    function pause() {
        state.playing = false;
        dom.play.textContent = "▶";
        if (state.timer) {
            clearTimeout(state.timer);
            state.timer = null;
        }
    }

    function togglePlay() {
        if (state.playing) pause();
        else play();
    }

    function connectLive() {
        disconnectLive();
        var source = new EventSource(urls.stream + "?since=" + state.lastSeq + "&live=1");
        source.addEventListener("event", function (message) {
            try {
                appendEvents([JSON.parse(message.data)], true);
            } catch (error) {
                return;
            }
        });
        source.addEventListener("heartbeat", function () {});
        source.onerror = function () {
            dom.count.textContent = "live stream reconnecting…";
        };
        state.source = source;
    }

    function disconnectLive() {
        if (state.source) {
            state.source.close();
            state.source = null;
        }
    }

    function loadStatus() {
        fetchJson(urls.status)
            .then(function (data) {
                var sealed = Number(data.sealed_sources || 0);
                if (sealed > 0) {
                    dom.sealed.hidden = false;
                    dom.sealed.textContent = sealed + " sealed source(s) at rest (decrypt_replay off)";
                }
            })
            .catch(function () {});
    }

    function loadOracle() {
        fetchJson(urls.oracle)
            .then(function (data) {
                state.oracle = data;
            })
            .catch(function () {});
    }

    function loadManifest() {
        fetchJson(urls.manifest)
            .then(function (data) {
                state.digests = (data.artifacts || []).filter(function (row) {
                    return row.kind === "digest";
                });
            })
            .catch(function () {});
    }

    function bind() {
        dom.play.addEventListener("click", togglePlay);
        dom.speed.addEventListener("change", function () {
            state.speed = parseFloat(dom.speed.value) || 1;
        });
        dom.live.addEventListener("change", function () {
            state.live = dom.live.checked;
            if (state.live) {
                connectLive();
                setPlayhead(state.visible.length - 1);
            } else {
                disconnectLive();
            }
        });
        dom.host.addEventListener("change", function () {
            applyFilters();
            renderTimeline();
        });
        dom.kind.addEventListener("change", function () {
            applyFilters();
            renderTimeline();
        });
        dom.scrub.addEventListener("input", function () {
            pause();
            setPlayhead(parseInt(dom.scrub.value, 10) || 0);
        });
        dom.drawerClose.addEventListener("click", closeDrawer);
        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape") closeDrawer();
        });
        window.addEventListener("beforeunload", disconnectLive);
        window.addEventListener("resize", function () {
            if (state.visible.length) scheduleRender();
        });
    }

    function init() {
        bind();
        loadStatus();
        loadManifest();
        loadOracle();
        fetchJson(urls.events + "?limit=" + MAX_EVENTS + "&tail=1")
            .then(function (data) {
                appendEvents(data.events || [], false);
                populateFilters();
                applyFilters();
                renderTimeline();
                setPlayhead(state.visible.length - 1);
                if (state.live) connectLive();
            })
            .catch(function () {
                dom.count.textContent = "campaign spine unavailable";
            });
    }

    init();
})();
