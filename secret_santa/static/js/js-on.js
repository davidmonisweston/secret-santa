// Loaded before the page is drawn, so CSS can keep the present wrapped from the first paint.
// If santa.js then fails to load or run, take the class off again so the giftee shows.
document.documentElement.classList.add("js");
window.addEventListener("load", function () {
  if (!window.santaReady) document.documentElement.classList.remove("js");
});
