// Куда едет страница. Подключён в начале: решать надо до первого кадра новой страницы.
// Старый браузер этих событий не знает и просто открывает страницы как обычно.
{
  // глубина экрана: больше номер, значит едем вперёд
  const place = url => {
    const path = url.pathname, last = path.split('/').pop();
    if (/\/audits\/\d+\/\d+$/.test(path)) return 5 + last / 100;
    if (/\/(login|signup)$/.test(path)) return 1;
    if (/\/app\/start$/.test(path)) return 2;
    if (/\/(app|my)$/.test(path)) return 3;
    if (/\/checklist$/.test(path)) return 4;
    if (/\/checklist\/about$/.test(path)) return 3.5;
    if (/\/checklist\/items\//.test(path)) return 4.5;
    if (/\/(points|my\/audits)\/\d+$/.test(path)) return 4;
    if (last === 'finish') return 6;
    if (last === 'result') return 7;
    return /\/(tasks|r)\//.test(path) ? 8 : 0;
  };
  const kind = (from, to) => {
    const a = place(from), b = place(to);
    if (a === b) return 'same';
    if (!a && to.pathname.endsWith('/login')) return 'door';
    if (b > a && a > 5 && b < 6) return 'deck';
    return b > a ? 'forward' : 'back';
  };
  // Пока экраны едут, браузер отдаёт нажатия не кнопке, а всей странице. Обрываем движение и жмём то, что под пальцем.
  let moving = null, tapped = null;
  const watch = t => { moving = t; t.finished.finally(() => { if (moving === t) moving = null; }); };
  addEventListener('pointerdown', e => {
    tapped = moving ? { x: e.clientX, y: e.clientY } : null;
    if (moving) { moving.ready.catch(() => {}); moving.skipTransition(); }
  }, true);
  addEventListener('pointerup', e => {
    if (!tapped || e.target !== document.documentElement) return;
    const { x, y } = tapped;
    tapped = null;
    if (Math.hypot(e.clientX - x, e.clientY - y) < 12) document.elementFromPoint(x, y)?.closest('a,button,label,summary,input,textarea')?.click();
  }, true);
  let opened;
  addEventListener('click', e => { opened = e.target.closest('.door'); });
  addEventListener('pageswap', e => {
    if (!e.viewTransition || !e.activation?.entry?.url) return;
    const type = kind(new URL(location.href), new URL(e.activation.entry.url));
    e.viewTransition.types.add(type);
    if (type === 'door' && opened) opened.style.viewTransitionName = 'screen';
    const sheet = document.querySelector('dialog[open]');
    if (sheet) { sheet.style.viewTransitionName = 'sheet'; sessionStorage.setItem('sheet', '1'); }
  });
  addEventListener('pagereveal', e => {
    if (!e.viewTransition || !window.navigation?.activation?.from?.url) return;
    const type = kind(new URL(navigation.activation.from.url), new URL(location.href));
    // следующая карточка уже лежала под этой. Пока идёт переход, браузер не принимает касаний, быстрый свайп терялся бы
    const sheet = sessionStorage.getItem('sheet');
    sessionStorage.removeItem('sheet');
    if (type === 'deck' && !sheet) {
      e.viewTransition.ready.catch(() => {});
      return e.viewTransition.skipTransition();
    }
    e.viewTransition.types.add(type);
    watch(e.viewTransition);
    if (type !== 'door') return;
    const main = document.querySelector('main');
    main.style.viewTransitionName = 'screen';
    e.viewTransition.finished.finally(() => { main.style.viewTransitionName = ''; });
  });
  // Браузер без переходов между страницами: новый экран хотя бы мягко въезжает с нужной стороны
  if (!('onpagereveal' in window) && document.referrer.startsWith(location.origin)) {
    const type = kind(new URL(document.referrer), new URL(location.href));
    if (type === 'forward' || type === 'back' || type === 'door') document.documentElement.classList.add('ease-in', type);
  }
}
addEventListener('DOMContentLoaded', () => {
  // Балл набегает вместе с полосой
  const num = document.querySelector('.num'), still = matchMedia('(prefers-reduced-motion:reduce)').matches;
  if (!num || still) return;
  const total = +num.textContent, from = performance.now();
  const tick = now => {
    const part = Math.min(1, (now - from) / 1000);
    num.textContent = Math.round(total * (1 - (1 - part) ** 4));
    if (part < 1) requestAnimationFrame(tick);
  };
  if (total) requestAnimationFrame(tick);
});
