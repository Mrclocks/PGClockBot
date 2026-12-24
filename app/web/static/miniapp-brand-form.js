/* «مینی‌اپ» settings tab: live preview of the chosen preset brand colour. */
(function () {
  "use strict";

  const DEFAULT_ACCENT = "#0071e3";

  /** The colour the form would save, for the preview. */
  function chosenColour(root) {
    const picked = root.querySelector('input[name="miniapp_accent_color"]:checked');
    return (picked && picked.getAttribute("data-accent")) || DEFAULT_ACCENT;
  }

  function bind(root) {
    const preview = root.querySelector("[data-accent-preview]");
    const update = () => {
      if (!preview) return;
      preview.style.setProperty("--preview", chosenColour(root));
    };
    root.addEventListener("change", update);
    update();
  }

  function start() {
    document.querySelectorAll("[data-miniapp-accent]").forEach(bind);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
