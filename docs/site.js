// After the first release, put its version here, for example "1.0.0", and again for each later one.
// While it is empty, the pages say that there is no installer yet.
const RELEASE = "";
const REPO = "https://github.com/XenoraAI/data-myna";

if (RELEASE) {
  for (const el of document.querySelectorAll("[data-before]")) el.hidden = true;
  for (const el of document.querySelectorAll("[data-after]")) el.hidden = false;
  for (const el of document.querySelectorAll("[data-version]")) el.textContent = RELEASE;
  for (const el of document.querySelectorAll("[data-file]")) {
    const a = document.createElement("a");
    a.href = `${REPO}/releases/download/v${RELEASE}/DataMyna-${RELEASE}-${el.dataset.file}`;
    a.textContent = `Download for ${el.closest("li").querySelector("h3").textContent}`;
    el.replaceChildren(a);
  }
}

// Sample screens. Without this script they are a row that scrolls, and each picture is a link to itself.
const deck = document.querySelector(".deck");
if (deck) {
  const slides = [...deck.children], [back, next] = document.querySelectorAll(".arrows button"), count = document.querySelector(".count");
  let now = 0;
  const go = (i) => {
    now = Math.max(0, Math.min(slides.length - 1, i));
    slides.forEach((s, k) => {
      s.style.setProperty("--n", Math.max(0, k - now));
      s.classList.toggle("gone", k < now);
      s.inert = k !== now;
    });
    count.textContent = `${now + 1} of ${slides.length}`;
    // Not "disabled": that would drop the keyboard focus at the first and the last slide.
    back.setAttribute("aria-disabled", now === 0);
    next.setAttribute("aria-disabled", now === slides.length - 1);
  };
  back.addEventListener("click", () => go(now - 1));
  next.addEventListener("click", () => go(now + 1));
  deck.addEventListener("keydown", (e) => {
    const to = { ArrowLeft: now - 1, ArrowRight: now + 1, Home: 0, End: slides.length - 1 }[e.key];
    if (to === undefined || e.metaKey || e.ctrlKey || e.altKey) return;
    e.preventDefault();
    deck.focus({ preventScroll: true }); // the focused picture may be on the slide that leaves
    go(to);
  });
  let from;
  deck.addEventListener("touchstart", (e) => { from = e.touches.length === 1 ? e.touches[0] : null; }, { passive: true });
  deck.addEventListener("touchend", (e) => {
    if (!from) return;
    const x = e.changedTouches[0].clientX - from.clientX, y = e.changedTouches[0].clientY - from.clientY;
    if (Math.abs(x) > 40 && Math.abs(x) > 1.5 * Math.abs(y)) go(now - Math.sign(x));
  });
  go(0);

  const large = document.querySelector(".large"), picture = large.querySelector("img");
  deck.addEventListener("click", (e) => {
    const a = e.target.closest("a");
    if (!a || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    const small = a.querySelector("img");
    picture.src = small.currentSrc || small.src;
    picture.alt = small.alt;
    large.showModal(); // Escape closes it and puts the focus back
    large.scrollTo(210, 0); // on a phone the picture is wider than the screen: start right of the sidebar
  });
  large.addEventListener("click", (e) => e.target !== picture && large.close());
}
