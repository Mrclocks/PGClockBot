/* «منتظر شما» on the home page: the cards slide under the finger (scroll snap); «بعدی» and the dots follow. */
(() => {
  'use strict';
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  const cardsOf = (track) => Array.from(track.querySelectorAll('[data-deck-card]'));

  /* The card whose edge is nearest to the start edge; works in both writing directions. */
  function current(track) {
    const cards = cardsOf(track);
    const at = Math.abs(track.scrollLeft);
    const step = cards.length > 1 ? Math.abs(cards[1].offsetLeft - cards[0].offsetLeft) : 1;
    return Math.min(cards.length - 1, Math.round(at / (step || 1)));
  }

  function paint(deck) {
    const track = deck.querySelector('[data-deck-track]');
    const dots = deck.querySelectorAll('[data-deck-dots] > i');
    if (!track || !dots.length) return;
    const index = current(track);
    dots.forEach((dot, i) => dot.classList.toggle('on', i === index));
  }

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-deck-next]');
    const track = button && button.closest('[data-deck-track]');
    if (!track) return;
    const cards = cardsOf(track);
    const next = cards[(current(track) + 1) % cards.length];
    const left = next.offsetLeft - cards[0].offsetLeft;
    track.scrollTo({ left, behavior: calm.matches ? 'auto' : 'smooth' });
  });

  /* Capture: scroll does not bubble, and /home/body swaps the whole block after load. */
  let frame = 0;
  document.addEventListener('scroll', (event) => {
    const deck = event.target instanceof Element && event.target.closest('[data-home-deck]');
    if (!deck || frame) return;
    frame = requestAnimationFrame(() => { frame = 0; paint(deck); });
  }, { capture: true, passive: true });
})();
