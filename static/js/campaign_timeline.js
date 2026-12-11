(function () {
    "use strict";

    var root = document.getElementById("ct-root");
    if (!root) return;

    var SVG_NS = "http://www.w3.org/2000/svg";
    var LANE_HEIGHT = 26;
    var MARGIN = { top: 24, right: 24, bottom: 30, left: 124 };
    var MAX_EVENTS = 5000;
    var DETAIL_DEBOUNCE_MS = 90;
    var PLAY_STEP_MS = 600;
    var TOAST_MS = 4500;
    var TOAST_KINDS = {
        shell: ["First Blood", "danger"],
        exploit: ["Exploit outcome", "danger"],
        deny: ["Guard blocked", "warn"],
        lateral: ["Lateral move", "warn"]
    };
    var urls = {
        events: root.dataset.eventsUrl,
        stream: root.dataset.streamUrl,
        diff: root.dataset.diffUrl,
        graph: root.dataset.graphUrl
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
        visible: [],
        lanes: [],
        laneOf: Object.create(null),
        playhead: 0,
        playing: false,
        speed: 1,
        live: true,
        source: null,
        timer: null,
        lastSeq: 0,
        domain: { min: 0, max: 1 },
        width: 800,
        pins: [],
        playheadLine: null,
        detailSeq: 0,
        detailTimer: null,
        graph: null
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
        var hosts = Object.create(null);
        var kinds = Object.create(null);
        state.events.forEach(function (event) {
            if (event.host) hosts[event.host] = true;
            if (event.kind) kinds[event.kind] = true;
        });
        fillSelect(dom.host, Object.keys(hosts).sort());
        fillSelect(dom.kind, Object.keys(kinds).sort());
    }

    function appendEvents(rows) {
        var follow = state.live && state.playhead >= state.visible.length - 1;
        var added = 0;
        (rows || []).forEach(function (row) {
            var seq = Number(row.seq);
            if (!seq || state.bySeq[seq]) return;
            state.bySeq[seq] = true;
            state.events.push(row);
            state.lastSeq = Math.max(state.lastSeq, seq);
            added += 1;
            maybeToast(row);
        });
        if (!added) return;
        applyFilters();
        renderTimeline();
        if (follow) setPlayhead(state.visible.length - 1);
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
        if (state.playheadLine) {
            var x = event ? xScale(event.ts) : state.width - MARGIN.right;
            state.playheadLine.setAttribute("x1", x);
            state.playheadLine.setAttribute("x2", x);
        }
        state.pins.forEach(function (pin, index) {
            pin.classList.toggle("ct-past", index <= state.playhead);
        });
        scheduleDetails(event);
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

    function scheduleDetails(event) {
        if (state.detailTimer) clearTimeout(state.detailTimer);
        state.detailTimer = setTimeout(function () {
            renderAttack();
            renderStory();
            if (event) {
                loadDiff(event.ts);
                loadGraph(event.ts);
                openDrawer(state.playhead);
            }
        }, DETAIL_DEBOUNCE_MS);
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
        var token = ++state.detailSeq;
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

    function renderGraph(data) {
        dom.graph.replaceChildren();
        var nodes = data.nodes || [];
        var edges = data.edges || [];
        if (!nodes.length) {
            dom.graph.appendChild(textNode("div", "no world state at this instant", "ct-graph-empty"));
            return;
        }
        if (window.vis && window.vis.Network) {
            if (state.graph) {
                state.graph.destroy();
                state.graph = null;
            }
            dom.graph.replaceChildren();
            state.graph = new window.vis.Network(
                dom.graph,
                {
                    nodes: new window.vis.DataSet(nodes),
                    edges: new window.vis.DataSet(edges)
                },
                {
                    physics: false,
                    interaction: { hover: true },
                    nodes: { shape: "dot", size: 12, font: { color: "#c9d1d9", size: 10 } },
                    edges: { arrows: "to", color: { color: "#2ea04355" }, font: { color: "#8b949e", size: 8 } }
                }
            );
            return;
        }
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

    function renderAttack() {
        dom.attack.replaceChildren();
        var counts = Object.create(null);
        state.visible.slice(0, state.playhead + 1).forEach(function (event) {
            if (!event.mitre_id) return;
            counts[event.mitre_id] = (counts[event.mitre_id] || 0) + 1;
        });
        var ids = Object.keys(counts).sort();
        if (!ids.length) {
            dom.attack.appendChild(textNode("span", "no ATT&CK techniques yet", "ct-muted"));
            return;
        }
        ids.forEach(function (id) {
            var cell = textNode("span", id + " ×" + counts[id], "ct-tech");
            cell.dataset.level = counts[id] >= 3 ? "hot" : counts[id] === 2 ? "warm" : "cold";
            dom.attack.appendChild(cell);
        });
    }

    function renderStory() {
        dom.story.replaceChildren();
        var windowEvents = state.visible.slice(Math.max(0, state.playhead - 9), state.playhead + 1);
        if (!windowEvents.length) {
            dom.story.appendChild(textNode("li", "no narrative yet", "ct-muted"));
            return;
        }
        windowEvents.forEach(function (event) {
            var prefix = event.task_id ? "[" + event.task_id + "] " : "";
            var line = prefix + (event.title || event.kind);
            dom.story.appendChild(textNode("li", line));
        });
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
        dom.drawer.hidden = false;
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
        var label = spec[0];
        var detail = event.guard === "deny" ? event.title : event.host || event.title;
        showToast(label + (detail ? ": " + detail : ""), spec[1]);
    }

    function tick() {
        if (!state.playing) return;
        if (state.playhead >= state.visible.length - 1) {
            if (!state.live) {
                pause();
                return;
            }
            state.timer = setTimeout(tick, PLAY_STEP_MS / state.speed);
            return;
        }
        setPlayhead(state.playhead + 1);
        state.timer = setTimeout(tick, PLAY_STEP_MS / state.speed);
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
                appendEvents([JSON.parse(message.data)]);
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
            if (state.visible.length) renderTimeline();
        });
    }

    function init() {
        bind();
        fetchJson(urls.events + "?limit=" + MAX_EVENTS)
            .then(function (data) {
                appendEvents(data.events || []);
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
