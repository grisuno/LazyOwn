# Loop Console static assets

`common.js` is the only shared script: CSRF-aware `fetch` helpers (`LZ.get`,
`LZ.post`), escaping, timestamp/severity formatting and the task picker. Each
page keeps its own inline script because the console pages are small and the
shared surface is tiny.

The console uses `vis-network` (already vendored in `static/js/`) for the task
graph and Bootstrap classes from the base template for layout. The shared CSS
lives at `static/css/loop_console.css`.
