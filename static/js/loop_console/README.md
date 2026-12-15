# Loop Console static assets

`common.js` carries the shared basics: CSRF-aware `fetch` helpers (`LZ.get`,
`LZ.post`), escaping, timestamp/severity formatting and the task picker.

`live.js` renders the live operator console used by the board, the task detail
and the chat page. One `LZLive.createFeed(container, options)` instance owns a
filterable feed, a typing model bubble fed by `stream` activity records, command
and finding cards, and the two live sources: `attachActivity(task)` tails the
task activity SSE endpoint (reconnecting with its cursor) and
`attachLoopLog(loopId)` polls the loop subprocess log so the full cmd2 output is
visible next to the model text.

Each page keeps its own inline script for wiring; the shared rendering lives
here.

The console uses `vis-network` (already vendored in `static/js/`) for the task
graph and Bootstrap classes from the base template for layout. The shared CSS
lives at `static/css/loop_console.css`.
