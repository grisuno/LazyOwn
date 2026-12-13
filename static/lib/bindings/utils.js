// vis-network example utilities stub
// Required by graph.html template - provides helper functions used in vis examples.
var exampleUtils = (function () {
    "use strict";
    function generateOptions(container) { return {}; }
    function addToBody(network) { document.body.appendChild(network.canvas.frame); }
    function destroy(container) { if (container.__network) { container.__network.destroy(); } }
    return { generateOptions: generateOptions, addToBody: addToBody, destroy: destroy };
})();
