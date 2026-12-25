// Лендинг: один телефон на всю страницу. Сначала ищет просрочку на витрине, потом встаёт на место, а прокрутка переключает в нём экраны.
const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const calm = matchMedia('(prefers-reduced-motion:reduce)').matches;
const page = document.documentElement, road = $('.road'), phone = $('.main'), island = $('.isl', phone);
page.classList.add('js');
try { sessionStorage.setItem('intro', '1'); } catch { /* приватный режим: заставка на экране входа сыграет ещё раз */ }

const clamp = (v, a = 0, b = 1) => Math.max(a, Math.min(b, v)), mix = (a, b, k) => a + (b - a) * k;
const replay = (el, name) => { el.classList.remove(name); void el.offsetWidth; el.classList.add(name); };
function count(el, to, ms = 700) {  // число доезжает до нового значения
  const from = el.now ?? parseInt(el.textContent, 10), start = performance.now(), id = el.run = (el.run || 0) + 1;
  el.now = to;
  const put = v => { el.textContent = el.dataset.money ? `${v.toLocaleString('ru-RU')} ₽` : v; };
  if (calm) { put(to); return; }
  requestAnimationFrame(function tick(now) {
    if (el.run !== id) return;
    const k = clamp((now - start) / ms);
    put(Math.round(from + (to - from) * (1 - (1 - k) ** 3)));
    if (k < 1) requestAnimationFrame(tick);
  });
}
// уведомление в чёрной капсуле сверху
const ping = text => {
  $('em', island).textContent = text;
  island.classList.add('talk');
  clearTimeout(ping.timer);
  ping.timer = setTimeout(() => island.classList.remove('talk'), 2100);
};
// карточка вылетает из-за телефона и садится на своё место справа
const fly = el => {
  if (calm || !el.offsetWidth) return;
  const from = phone.getBoundingClientRect(), to = el.getBoundingClientRect();
  el.animate([{ transform: `translate(${from.x + from.width / 2 - to.x - to.width / 2}px,${from.y + from.height * .6 - to.y}px) scale(.5) rotate(-8deg)`, opacity: 0 }, { opacity: 1, offset: .3 }, { transform: 'none', opacity: 1 }],
    { duration: 750, easing: 'cubic-bezier(.2,1.25,.35,1)' });
};

// --- «Как это работает»: сняли пачку, пекарня убрала и прислала фото, владелец принял. Не нажали сами, показываем.
const story = (() => {
  const cam = $('.cam'), how = $('.how'), later = {};
  const on = name => road.classList.contains(name);
  const soon = (name, ms, run) => { clearTimeout(later[name]); later[name] = setTimeout(run, calm ? 0 : ms); };
  const shoot = () => {
    if (cam.classList.contains('shot')) return;
    replay($('.flash', cam), 'go1');
    cam.classList.add('shot'); phone.classList.add('popped'); how.classList.add('shot1');
    navigator.vibrate?.(8);
  };
  const aim = () => { cam.classList.remove('shot'); phone.classList.remove('popped'); how.classList.remove('shot1'); };
  const fix = () => {
    if (on('fixed')) return;
    road.classList.add('fixed');
    soon('flash', 560, () => $$('.fix .flash').forEach(f => replay(f, 'go1')));
    soon('ping', 1000, () => { if (frame === 2) ping('Пекарня прислала фото'); });
  };
  const reset = () => { clearTimeout(later.ping); road.classList.remove('fixed', 'taken'); };
  $('.shutter').addEventListener('click', shoot);
  $$('[data-fix]').forEach(b => b.addEventListener('click', () => { clearTimeout(later.fix); if (on('fixed') && b.classList.contains('photo')) reset(); else fix(); }));
  $('[data-accept]').addEventListener('click', () => { if (on('taken')) return; road.classList.add('taken'); ping('Задача закрыта'); });
  return n => {
    ['shoot', 'fix'].forEach(name => clearTimeout(later[name]));
    if (n === 1) soon('shoot', 1300, shoot); else aim();
    if (n === 2) soon('fix', 2600, fix);
    if (n > 2) road.classList.add('fixed');
    if (n < 2) reset();
  };
})();

// --- Телефон и прокрутка
let frame = 0;  // 0 витрина, 1–3 как это работает, 4 проба, 5 чек-лист, 6 цена
{
  const stage = $('.stage'), pan = $('.pan'), rail = $('.rail'), hold = $('.hold'), lite = $('.lite'), scene = $('.scene'), price = $('.price');
  const parts = $$('.part'), steps = $$('.steps button'), tell = $('.tell'), blink = $('.lamp .flash'), cap = $('.cap'), clock = $('#clock'), fixer = $('.fix'), slot = $('.mate .lens'), lens = $('.lens', phone);
  const all = $$('.hit').map(el => ({ el, x: +el.dataset.x, text: el.dataset.text })), found = new Set();
  const HIGH = 740, START = .694;  // высота телефона в стилях и его размер на витрине
  const LONG = [0, .36, .36, .42, .5, .45];  // сколько окон листать на каждом экране

  let wide, view, room = 50, reach, share, size, stick, top, shift, starts, screens = [], hits = all, route = [0], dots = [];
  let x = -240, y = 620, vx = 0, vy = 0, tilt = -10, goal = 0, leg = 0, wait = 0, idle = 0, held = null, near = null;
  let last = 0, going = false, pos = 0, busy = page.classList.contains('boot');  // busy: ещё идёт заставка, телефон ждёт за кадром

  const probe = document.createElement('div');  // высота окна без прыжков от адресной строки
  probe.style.cssText = 'position:fixed;top:0;width:0;height:100svh;visibility:hidden';
  document.body.append(probe);

  const longer = shelf => {  // огромный монитор: одной витрины не хватает, ставим такие же по бокам
    if (shelf.children.length < 2) for (const x of [-3040, 3040]) { const side = shelf.firstElementChild.cloneNode(); side.setAttribute('x', x); shelf.append(side); }
  };
  const fit = () => {
    const w = road.clientWidth, base = road.getBoundingClientRect().top + scrollY, at = el => el.getBoundingClientRect().top + scrollY - base;
    wide = matchMedia('(min-width:1000px) and (min-aspect-ratio:1/1)').matches;  // большой планшет стоя тоже узкий: сбоку второй телефон не поместится
    view = probe.offsetHeight || innerHeight;
    // по витрине телефон ездит от края до края; на узком экране он почти стоит, а едет витрина
    const half = Math.max(24, w / 2 - 130);
    if (w > 2800) $$('.shelf').forEach(longer);
    reach = Math.max(370, half); share = Math.min(1, half / reach);
    const tall = Math.max(...$$('.pin .text').map(t => t.offsetHeight));  // самый длинный текст над телефоном
    const low = !wide && view < 520 && w > 560;
    page.classList.toggle('low', low);
    size = low ? clamp((view - 34) / HIGH, .4, 1) : wide ? clamp(Math.min((view - 52) / HIGH, (Math.max(w * .82, w - 272) - 68) / 884), .62, 1.3)  // 884: телефон и ещё один поменьше с каждой стороны
      : clamp(Math.min((view - (w > 480 ? 78 : 64) - tall) / HIGH, (w - 48) / 340), .44, w > 600 ? 1.5 : 1.1);
    stick = wide || low ? (view - HIGH * size) / 2 : view - HIGH * size - 18;
    room = Math.max(50, stick - tall - 24);  // за столько до конца текст уже выше телефона
    page.style.setProperty('--view', `${view}px`); page.style.setProperty('--size', size);
    if (wide) slot.append(fixer); else if (fixer.parentNode !== lens) $('.boss').before(fixer);
    const steer = LONG.map(k => Math.max(k * view, k && 280)), long = steer.reduce((a, b) => a + b);
    scene.style.height = `${view + long}px`;
    top = at(stage) + 10;
    const end = wide ? road.offsetHeight : at($('.ask')), pin = at(scene);
    rail.style.top = `${top}px`; rail.style.height = `${end - top}px`;
    hold.style.setProperty('--stick', `${stick}px`); hold.style.setProperty('--tall', `${HIGH * size}px`);
    shift = low ? hold.offsetLeft + 170 - w / 2 : 0;
    starts = [Math.max(0, top + HIGH * START + 30 - view), pin];
    for (let i = 1; i < 5; i++) starts.push(starts[i] + steer[i]);
    starts.push(wide ? at(price) + (price.offsetHeight - view) / 2 : at(price));
    hits = all.filter(h => Math.abs(h.x) <= reach + 40);
    route = hits.map(h => h.x);
    if (dots.length !== hits.length) { $$('i', island).forEach(d => d.remove()); dots = hits.map(() => document.createElement('i')); island.append(...dots); found.clear(); }
    screens = $$('.scr', lens);
    road.dataset.try = starts[4] + 4;
    show(frame, true);
  };
  const show = (n, again) => {
    if (n === frame && !again) return;
    const was = frame;
    frame = n;
    screens.forEach(s => { const i = +s.dataset.n; s.classList.toggle('on', i === n); s.classList.toggle('past', i < n); s.inert = i !== n; });
    if (wide) { fixer.classList.add('on'); fixer.classList.remove('past'); fixer.inert = n !== 2; }
    parts.forEach(p => {
      const mine = p.dataset.f.split(' ').map(Number), on = mine.includes(n);
      p.classList.toggle('on', on); p.classList.toggle('past', !on && mine[0] < n);
      if (p.dataset.f !== '6') p.inert = !on;
    });
    $('.how').dataset.at = clamp(n, 1, 3);
    steps.forEach((b, i) => { b.classList.toggle('on', i + 1 === n); if (i + 1 === n) { tell.textContent = $('span', b).textContent; b.setAttribute('aria-current', 'step'); } else b.removeAttribute('aria-current'); });
    scene.classList.toggle('dark', n === 4);
    phone.classList.toggle('lampy', !n);
    clock.textContent = $(`.scr[data-n="${n}"]`, lens)?.dataset.time || clock.textContent;
    if (was !== n) { island.classList.remove('talk'); story(n); }
  };
  const read = () => {  // какой экран показывать в этом месте страницы
    const s = scrollY, early = .5;
    let n = pos < .5 ? 0 : 1;
    if (n) { for (let i = 2; i < 6; i++) if (s >= starts[i]) n = i; if (s >= starts[6] - view * early) n = 6; }
    show(n);
    if (!wide) { $('.how').classList.toggle('late', s < starts[1] - 50); price.classList.toggle('late', s < starts[6] - room); }  // текст ждёт, пока выйдет из-за телефона
    steps.forEach((b, i) => b.style.setProperty('--k', n > i + 1 ? 1 : n ? clamp((s - starts[i + 1]) / (starts[i + 2] - starts[i + 1])) : 0));
    scene.style.setProperty('--round', `${(1 - clamp((s - starts[1] + 90) / 90)) * (wide ? 48 : 28)}px`);
  };
  const say = text => {
    if (cap.textContent === text) return;
    const line = document.createElement('span');
    line.className = 'new'; line.textContent = text;
    cap.replaceChildren(line);
  };
  const look = () => {
    const hit = !frame && y < 60 && hits.find(h => Math.abs(h.x - x) < (h === near ? 62 : 46)) || null;
    if (hit === near) return;
    near?.el.classList.remove('on');
    near = hit;
    if (!hit) return found.size === hits.length || say(found.size ? 'Ищем дальше' : 'Подвигайте телефон');
    hit.el.classList.add('on');
    replay(blink, 'go1');
    if (found.size === hits.length) { found.clear(); dots.forEach(d => d.classList.remove('on')); }
    found.add(hit);
    dots.forEach((d, i) => d.classList.toggle('on', i < found.size));
    say(hit.text);
    if (held) navigator.vibrate?.(8);
  };
  const wish = () => clamp((scrollY - starts[0]) / Math.max(1, starts[1] - starts[0]));  // 0 телефон у витрины, 1 на своём месте
  const draw = () => {
    const k = clamp((pos - .1) / .8), e = calm ? Math.round(k) : k * k * (3 - 2 * k);
    const seen = x * share, down = Math.max(0, scrollY + stick - top), px = mix(seen, shift, e), scale = mix(START, size, e), lean = tilt * (1 - e);
    pan.style.transform = `translateX(${seen - x}px)`;
    phone.style.transform = `translate3d(${px - shift}px,${y * (1 - e)}px,0) scale(${scale}) translateY(370px) rotate(${lean}deg) translateY(-370px)`;
    phone.classList.toggle('still', pos === 1);
    // картинка на экране едет навстречу, поэтому совпадает с витриной
    if (pos < 1) lite.style.transform = `scale(${1 / START}) rotate(${-lean}deg) translate(${-x - (px - seen)}px,${-y - down}px)`;
  };
  const move = dt => {
    if (idle > 0) idle -= dt;
    else if (!held && Math.abs(goal - x) < 6 && (wait += dt) > 1.7) { wait = 0; goal = route[leg = (leg + 1) % route.length]; }
    const stiff = idle > 0 || held ? 130 : 20, slow = 2 * Math.sqrt(stiff);
    vx += ((goal - x) * stiff - vx * slow) * dt; x += vx * dt;
    vy += (-y * 26 - vy * 8.6) * dt; y += vy * dt;
    tilt += (clamp(vx * .012, -9, 9) - tilt) * Math.min(1, dt * 9);
  };
  const tick = now => {
    // на слабом телефоне кадры редкие: проходим их мелкими шагами, иначе движение отстаёт от руки
    const gone = clamp((now - last) / 1000 || .016, .001, .12), bits = Math.ceil(gone / .016), to = wish();
    last = now;
    if (pos < 1) for (let i = 0; i < bits; i++) move(gone / bits);
    pos = Math.abs(to - pos) < .0005 ? to : mix(pos, to, 1 - Math.exp(-gone * 14));
    draw(); read(); look();
    going = !document.hidden && (pos < 1 || pos !== to);
    if (going) requestAnimationFrame(tick);
  };
  const wake = () => {
    if (busy) return;
    if (calm) { pos = wish(); draw(); read(); look(); return; }
    if (!going) { going = true; last = performance.now(); requestAnimationFrame(tick); }
  };
  const take = to => { goal = clamp(to, -reach, reach); idle = 2.4; wait = 0; leg = 0; };

  stage.addEventListener('pointerdown', e => {
    if (e.button || !e.isPrimary) return;
    held = { from: e.clientX, x: goal = x };
    stage.setPointerCapture(e.pointerId);
  });
  stage.addEventListener('pointermove', e => {
    const box = stage.getBoundingClientRect();
    if (e.pointerType === 'mouse') take((e.clientX - box.left - box.width / 2) / share);  // мышью: телефон идёт за курсором
    else if (held && e.isPrimary) take(held.x + (e.clientX - held.from) * Math.min(1.6, 1 / share));
  });
  for (const name of ['pointerup', 'pointercancel']) stage.addEventListener(name, () => { held = null; });
  $$('[data-go]').forEach(b => b.addEventListener('click', () => scrollTo({ top: road.offsetTop + starts[+b.dataset.go] + 4, behavior: calm ? 'auto' : 'smooth' })));
  const refit = () => { fit(); wake(); };
  addEventListener('scroll', wake, { passive: true });
  addEventListener('resize', refit);
  scene.addEventListener('animationend', e => { if (e.target === scene) refit(); });  // пока сцена едет после заставки, её место мерить рано
  document.addEventListener('visibilitychange', wake);
  document.fonts?.ready.then(refit);
  addEventListener('load', refit);
  fit();
  const enter = () => {
    if (calm) x = y = tilt = 0;
    pos = wish();
    if (pos >= 1) y = 0;
    draw(); read(); wake();
  };
  if (busy && share < 1) x = 0;  // на узком экране витрина едет за телефоном, а ей надо встать ровно под заставку
  enter();
  document.addEventListener('open', () => { if (busy) { busy = false; fit(); enter(); } }, { once: true });
  const free = () => { if (busy) { page.classList.remove('boot'); $('.intro')?.remove(); document.dispatchEvent(new Event('open')); } };
  addEventListener('load', () => { if (!page.dataset.boot) free(); });  // boot.js не доехал: открываем без заставки
  if (busy) setTimeout(free, 17000);
  // картинки разворачиваем заранее, чтобы это не попало на прокрутку
  addEventListener('load', () => $$('img').forEach(i => i.decode().catch(() => {})));
}

// --- Проба. Те же пункты, баллы и сроки, что в сервисе.
{
  const game = $('.quiz'), stack = $('.stack'), cards = $$('.card', stack), done = $('.done'), step = $('#step'), fall = $('.fall'), arc = $('.arc'), left = $('.try');
  const stale = cards.find(c => $('.dated', c)), pair = $('.ab', done);
  let at = 0, bad = [], drag = null, caught = 0, won = 0, timer;  // caught: 1 сервис нашёл просрочку, которую человек пропустил, 2 задача по ней создана
  const points = () => 100 - bad.reduce((sum, c) => sum + (won && c === stale ? 0 : +c.dataset.cost), 0), tally = () => $$('.pts').forEach(el => count(el, points()));
  const job = c => {
    const li = document.createElement('li'), due = document.createElement('small');
    li.dataset.of = li.textContent = c.dataset.fix; due.textContent = c.dataset.due; li.append(due);
    return li;
  };
  const place = () => {
    cards.forEach((c, i) => {
      if (i >= at) { c.classList.remove('fly'); c.style.transform = ''; $$('.veil', c).forEach(v => { v.style.opacity = 0; }); }
      c.classList.toggle('cur', i === at);
      c.classList.toggle('next', i === at + 1);
    });
    stack.style.setProperty('--p', 0);
    step.textContent = Math.min(at + 1, cards.length);
    left.style.setProperty('--n', bad.length); left.classList.toggle('busy', !!bad.length);
    const over = at >= cards.length;
    game.classList.toggle('over', over);
    done.hidden = !over;
    if (!over) return;
    $('h3', done).textContent = caught && bad.length === 1 ? 'Просрочку нашёл сервис' : bad.length > 1 ? 'Пекарня получит задачи' : 'Пекарня получит задачу';
    clearTimeout(timer);
    timer = setTimeout(photo, 1900);
    arc.style.setProperty('--v', points());
    $('ul', done).replaceChildren(...bad.map(job));
  };
  // Ради чего всё это: пекарня исправила и показала, а проверяющий никуда не ехал
  const mark = text => $$('li', fall).filter(li => li.dataset.of === stale.dataset.fix).forEach(li => { $('small', li).textContent = text; });
  const photo = () => {
    $('h3', done).textContent = 'Пекарня прислала фото';
    pair.hidden = false; game.classList.add('got');
    mark('прислали фото');
    if (frame === 4) ping('Пекарня прислала фото');
  };
  const take = () => {
    won = 1;
    game.classList.add('won'); left.classList.add('won');
    $('h3', done).textContent = 'Исправлено и принято';
    tally(); arc.style.setProperty('--v', points());
    mark('исправлено');
    navigator.vibrate?.(8);
  };
  const look = (card, read) => {
    caught = 1;
    game.classList.add('caught'); card.classList.add('scan');
    setTimeout(() => { if (caught === 1) { read.hidden = false; navigator.vibrate?.(8); } }, calm ? 0 : 750);
  };
  const hide = (card, read) => {
    if (caught) caught = 2;
    game.classList.remove('caught'); card.classList.remove('scan');
    setTimeout(() => { read.hidden = true; }, 420);
  };
  const say = no => {
    const card = cards[at], read = card && $('.dated', card);
    if (!card) return;
    if (read && !no) { place(); return look(card, read); }  // «Да» на просрочке: в сервисе срок считает не человек
    if (read) hide(card, read);
    document.dispatchEvent(new CustomEvent('step', { detail: 'try' }));
    card.classList.remove('drag', 'cur');
    card.classList.add('fly');
    $(no ? '.veil.n' : '.veil.y', card).style.opacity = 1;
    card.style.transform = `translateX(${no ? -140 : 140}%) rotate(${no ? -16 : 16}deg)`;
    setTimeout(() => { if (cards.indexOf(card) < at) card.classList.remove('fly'); }, 420);
    at++;
    if (no) {
      bad.push(card);
      tally();
      ping(`−${card.dataset.cost}, задача в пекарню`);
      fall.append(job(card));
      fly(fall.lastChild);
    }
    place();
  };
  $$('[data-say]').forEach(b => b.addEventListener('click', () => say(b.dataset.say === 'no')));
  $('[data-task]').addEventListener('click', () => say(true));
  $('[data-take]').addEventListener('click', take);
  $('[data-again]').addEventListener('click', () => { clearTimeout(timer); at = caught = won = 0; bad = []; pair.hidden = true; game.classList.remove('got', 'won'); left.classList.remove('won'); fall.replaceChildren(); arc.style.setProperty('--v', 100); tally(); place(); });
  cards.forEach(card => {
    const width = () => card.getBoundingClientRect().width;
    card.addEventListener('pointerdown', e => {
      if (e.button || !e.isPrimary || card !== cards[at] || caught === 1) return;
      drag = { x: e.clientX, t: e.timeStamp, dx: 0, w: width(), k: width() / card.offsetWidth };
      card.setPointerCapture(e.pointerId);
      card.classList.add('drag');
    });
    card.addEventListener('pointermove', e => {
      if (!drag || card !== cards[at]) return;
      const dx = drag.dx = e.clientX - drag.x, p = Math.min(1, Math.abs(dx) / (drag.w * .42));
      card.style.transform = `translateX(${dx / drag.k}px) rotate(${dx / drag.w * 13}deg)`;
      stack.style.setProperty('--p', p);
      $('.veil.y', card).style.opacity = dx > 0 ? Math.min(1, p * 1.6) : 0;
      $('.veil.n', card).style.opacity = dx < 0 ? Math.min(1, p * 1.6) : 0;
    });
    const drop = e => {
      if (!drag || card !== cards[at]) return;
      const { dx, t, w } = drag, fast = Math.abs(dx) / Math.max(1, e.timeStamp - t) > .55 && Math.abs(dx) > 30;
      drag = null;
      card.classList.remove('drag');
      if (e.type === 'pointerup' && (fast || Math.abs(dx) > Math.min(90, w * .3))) say(dx < 0); else place();
    };
    card.addEventListener('pointerup', drop);
    card.addEventListener('pointercancel', drop);
  });
  place();
}

// Полка шире экрана. В старых браузерах, где нет overflow:clip, Tab или поиск по странице сдвигали бы весь верх вбок.
$('.hero').addEventListener('scroll', e => { e.currentTarget.scrollLeft = 0; });

// --- Свой чек-лист: отметили, что есть в пекарне, пункты добавились, свежие сверху.
const name = (n, one, few, many) => { const a = n % 10, b = n % 100; return b > 10 && b < 15 || a > 4 || !a ? many : a === 1 ? one : few; };
{
  const total = $('#count'), list = $('.added'), rows = $$('li', list), word = $('span', total.parentNode);
  const fit = () => {  // отметили всё, а экран низкий: чуть мельче, чтобы ни один пункт не обрезало
    let k = 1; list.style.setProperty('--fit', k);
    while (list.scrollHeight > list.clientHeight + 1 && k > .76) list.style.setProperty('--fit', k = +(k - .04).toFixed(2));
    list.classList.toggle('more', list.scrollHeight > list.clientHeight + 1);
  };
  addEventListener('resize', fit); document.addEventListener('open', fit); document.fonts?.ready.then(fit);
  const set = (button, on, quiet) => {
    button.setAttribute('aria-pressed', on);
    const mine = rows.filter(r => r.dataset.of === button.dataset.has);
    mine.forEach(r => r.classList.toggle('on', on));
    if (on) list.prepend(...mine);
    fit();
    const n = +total.dataset.base + rows.filter(r => r.classList.contains('on')).length;
    count(total, n, 400);
    word.textContent = name(n, 'пункт', 'пункта', 'пунктов');
    if (quiet) return;
    if (on) mine.forEach(fly);
    ping(`${on ? '+' : '−'}${mine.length} ${name(mine.length, 'пункт', 'пункта', 'пунктов')}`);
  };
  $$('[data-has]').forEach((b, i) => {
    if (i < 2) set(b, true, true);
    b.addEventListener('click', () => set(b, b.getAttribute('aria-pressed') !== 'true'));
  });
}

// --- Сколько стоит: выбрали число пекарен, посчитали, в заявке отметили то же самое.
{
  const range = $('.calc input'), many = $('#many'), total = $('#total'), town = $$('.town svg'), sizes = $$('[name=size]');
  let own = false;  // в заявке уже выбрали сами
  total.dataset.money = 1; total.now = 990 * range.value;
  const set = (n, quiet) => {
    n = clamp(n, 1, 30);
    range.value = many.textContent = n;
    range.style.setProperty('--v', `${(n - 1) / 29 * 100}%`);
    town[0].parentNode.style.setProperty('--c', Math.max(2, Math.ceil(Math.sqrt(n))));
    town.forEach((s, i) => s.classList.toggle('on', i < n));
    count(total, n * 990, 450);
    if (!quiet && !own && sizes.length) sizes[n < 3 ? 0 : n < 11 ? 1 : 2].checked = true;
  };
  range.addEventListener('input', () => set(+range.value));
  $$('[data-add]').forEach(b => b.addEventListener('click', () => set(+range.value + +b.dataset.add)));
  sizes.forEach(r => r.addEventListener('change', () => { own = true; }));
  set(+range.value, true);
}

// --- «Подробнее»: лист вырастает из кнопки и туда же сворачивается.
{
  const tale = $('.tale'), button = $('[data-tale]');
  const from = () => { const b = button.getBoundingClientRect(), w = page.clientWidth; return `inset(${b.top}px ${w - b.right}px ${innerHeight - b.bottom}px ${b.left}px round 18px)`; };
  const grow = (frames, ms) => tale.animate(frames, { duration: calm ? 0 : ms, easing: 'cubic-bezier(.3,.9,.3,1)' }).finished.catch(() => {});
  const shut = async () => {
    if (!tale.open || tale.classList.contains('bye')) return;
    tale.classList.add('bye');
    await grow([{ clipPath: 'inset(0 0 0 0 round 0px)' }, { clipPath: from() }], 380);
    tale.classList.remove('bye'); tale.close(); page.classList.remove('told');
  };
  button.addEventListener('click', () => {
    page.classList.add('told');
    tale.showModal(); tale.scrollTop = 0;
    grow([{ clipPath: from() }, { clipPath: 'inset(0 0 0 0 round 0px)' }], 620);
  });
  tale.addEventListener('cancel', e => { e.preventDefault(); shut(); });
  $$('[data-shut]', tale).forEach(b => b.addEventListener('click', async () => {
    const to = b.dataset.shut;
    if (!to) return shut();
    tale.close(); page.classList.remove('told');  // уходим в другое место страницы, сворачивать в кнопку незачем
    if (to === 'ask') $('.ask').scrollIntoView({ behavior: calm ? 'auto' : 'smooth' });
    else scrollTo({ top: road.offsetTop + +road.dataset.try, behavior: calm ? 'auto' : 'smooth' });
  }));
}
page.dataset.ready = 1;
document.dispatchEvent(new Event('ready'));
