(() => {
  // Captured while the script runs at QWebEngineScript.DocumentCreation.
  // If injection works, this is "loading" (before DOMContentLoaded).
  const readyStateAtInjection = document.readyState;
  const injectedUrl = location.href;

  const addMarker = () => {
    const meta = document.createElement("meta");
    meta.setAttribute("name", "harper-poc");
    meta.setAttribute(
      "content",
      JSON.stringify({
        injectionPoint: "DocumentCreation",
        readyStateAtInjection,
        injectedUrl,
      }),
    );
    (document.head || document.documentElement).appendChild(meta);
    console.debug("[harper-poc] injected", {
      injectionPoint: "DocumentCreation",
      readyStateAtInjection,
      url: injectedUrl,
    });
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", addMarker, { once: true });
  } else {
    addMarker();
  }
})();
