// Haftungsausschluss beim ersten Besuch (Bestätigung wird lokal gemerkt)
(function consent() {
  const KEY = "ladepreise.disclaimer.v1";
  const box = document.getElementById("consent");
  if (!box) return;
  let seen = false;
  try { seen = localStorage.getItem(KEY) === "ok"; } catch (e) { /* Speicher gesperrt */ }
  if (seen) return;
  box.hidden = false;
  const ok = document.getElementById("consentOk");
  ok.focus();
  ok.addEventListener("click", () => {
    try { localStorage.setItem(KEY, "ok"); } catch (e) { /* dann eben beim nächsten Mal wieder */ }
    box.hidden = true;
  });
})();
