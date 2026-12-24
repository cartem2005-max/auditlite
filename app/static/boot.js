// Заставка сайта. Полка заполняется, пока грузятся стили, шрифт, скрипт и картинки. Последним встаёт молоко,
// полка съезжает на своё место на первом экране, и за молоком приходит телефон из site.js.
{
  const page = document.documentElement, intro = document.querySelector('.intro'), set = intro.querySelector('.set'), font = document.getElementById('font');
  const calm = matchMedia('(prefers-reduced-motion:reduce)').matches, start = performance.now();
  const PATIENCE = 6000, GIVE_UP = 15000;  // дольше первого числа картинки не ждём, они догрузятся; после второго открываем как есть
  let seen = false, dead = false;
  page.dataset.boot = 1;
  addEventListener('load', () => { dead = !page.dataset.ready; });  // site.js не доехал, ждать его незачем
  try { seen = sessionStorage.getItem('shop') === '1'; sessionStorage.setItem('shop', '1'); } catch { /* приватный режим: сыграет ещё раз */ }
  page.style.overflow = 'hidden'; page.style.scrollbarGutter = 'stable';  // без рывка вбок, когда вернётся полоса прокрутки

  // что загружено, от 0 до 1
  let fonts = 0, script = 0, pics = 0, whole = false;
  const wait = (type, on = document) => new Promise(done => on.addEventListener(type, done, { once: true }));
  const sheet = Object.assign(document.createElement('link'), { rel: 'stylesheet', href: font.href });
  const lettering = Promise.race([wait('load', sheet), wait('error', sheet)])
    .then(() => Promise.all([400, 500, 600].map(w => document.fonts.load(`${w} 20px Onest`, 'Пекарня 24'))))
    .catch(() => {}).then(() => { fonts = 1; });
  document.head.append(sheet);
  const drawing = (page.dataset.ready ? Promise.resolve() : wait('ready')).then(() => {
    script = 1;
    const all = [...document.images];
    return Promise.all(all.map(i => i.decode().catch(() => {}).then(() => { pics += 1 / all.length; })));
  });
  Promise.all([lettering, drawing]).then(() => { whole = true; });

  // с краёв к середине, молоко последним; то, что за краем экрана, стоит сразу
  const x = el => Math.abs(el.dataset.x), edge = innerWidth / 2 + 60;
  const all = [...set.querySelectorAll('.g')], milk = all.find(el => !x(el));
  const goods = all.filter(el => el !== milk && x(el) < edge).sort((a, b) => x(b) - x(a));
  all.forEach(el => { if (x(el) >= edge) el.classList.add('in'); });

  const leave = () => {
    page.style.overflow = page.style.scrollbarGutter = '';
    page.classList.remove('boot', 'open');
    intro.remove();
  };
  const open = () => {
    const stage = document.querySelector('.stage'), go = () => document.dispatchEvent(new Event('open'));
    if (!page.dataset.ready || calm || scrollY > 40 || location.hash) { leave(); go(); return; }  // пришли сразу к заявке или вернулись на середину
    const way = stage.getBoundingClientRect().top - set.getBoundingClientRect().top;
    page.classList.add('open'); page.classList.remove('boot');
    const slide = set.animate([{ transform: 'none' }, { transform: `translateY(${way}px)` }], { duration: 800, easing: 'cubic-bezier(.22,1,.36,1)', fill: 'forwards' });
    slide.finished.then(leave, leave);
    go();
  };

  let level = 0, shown = 0, last = start;
  requestAnimationFrame(function tick(now) {
    const gone = now - start, loaded = .15 * fonts + .35 * script + .5 * pics, creep = .7 * (1 - Math.exp(-gone / 3500));  // сеть молчит, а полка всё равно понемногу заполняется
    const done = whole || dead || gone > PATIENCE && page.dataset.ready || gone > GIVE_UP;
    level = Math.min(done ? 1 : Math.max(loaded, creep) * .96, level + (now - last) / (seen ? 260 : 950));
    last = now;
    while (shown < Math.ceil(level * goods.length - .001)) goods[shown++].classList.add('in');
    if (!done || shown < goods.length) { requestAnimationFrame(tick); return; }
    milk.classList.add('in');
    setTimeout(open, calm ? 0 : seen ? 160 : 420);
  });
}
