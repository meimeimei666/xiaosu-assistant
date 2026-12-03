function slideSelection() {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const entry = performance.getEntriesByType("navigation")[0];
  if (entry?.type === "reload") return;
  const from = window.navigation?.activation?.from?.url || document.referrer;
  if (!from || new URL(from).origin !== location.origin) return;

  const active = document.querySelector("nav a[aria-current]");
  const previous = Array.from(document.querySelectorAll("nav a"))
    .find(link => link.pathname === new URL(from).pathname);
  if (!active || !previous || previous === active) return;

  const start = previous.getBoundingClientRect();
  const end = active.getBoundingClientRect();
  const distance = start.x + start.width / 2 - end.x - end.width / 2;
  const pill = active.querySelector(".nav-pill");
  pill.animate([
    { transform: `translateX(${distance}px) scaleX(${start.width / end.width})` },
    { offset: .46, transform: `translateX(${distance * .32}px) scale(1.12, .94)` },
    { offset: .77, transform: `translateX(${-Math.sign(distance) * 2}px) scale(.98, 1.02)` },
    { transform: "none" },
  ], { duration: 360, easing: "cubic-bezier(.25,.65,.35,1)" });
}

slideSelection();
window.addEventListener("pageshow", event => {
  if (event.persisted) slideSelection();
});
