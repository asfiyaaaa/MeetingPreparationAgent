/* Landing page interactions: sticky nav, scroll reveals, pointer-tracked cards. */

document.addEventListener('DOMContentLoaded', () => {
    // --- Sticky nav border on scroll --------------------------------------
    const nav = document.getElementById('nav');
    const onScroll = () => nav.classList.toggle('scrolled', window.scrollY > 12);
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });

    // --- Reveal on scroll --------------------------------------------------
    const revealables = document.querySelectorAll('.reveal');
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (reduceMotion || !('IntersectionObserver' in window)) {
        revealables.forEach(el => el.classList.add('in'));
    } else {
        const observer = new IntersectionObserver((entries) => {
            entries.forEach((entry, i) => {
                if (!entry.isIntersecting) return;
                // Stagger siblings so a grid animates in as a wave, not a block.
                setTimeout(() => entry.target.classList.add('in'), i * 70);
                observer.unobserve(entry.target);
            });
        }, { threshold: 0.12, rootMargin: '0px 0px -60px 0px' });

        revealables.forEach(el => observer.observe(el));
    }

    // --- Pointer-tracked glow on feature cards -----------------------------
    if (!reduceMotion) {
        document.querySelectorAll('.feature').forEach(card => {
            card.addEventListener('pointermove', (e) => {
                const r = card.getBoundingClientRect();
                card.style.setProperty('--mx', `${e.clientX - r.left}px`);
                card.style.setProperty('--my', `${e.clientY - r.top}px`);
            });
        });
    }
});
