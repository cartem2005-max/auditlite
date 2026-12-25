// Открыли внутри Telegram: разворачиваемся на весь экран, и окно не сворачивается, когда листают вниз.
const telegram = window.TelegramWebviewProxy ? (name, data) => window.TelegramWebviewProxy.postEvent(name, JSON.stringify(data))
  : window.external?.notify ? (name, data) => window.external.notify(JSON.stringify({ eventType: name, eventData: data })) : null;
if (telegram) { telegram('web_app_ready', {}); telegram('web_app_expand', {}); telegram('web_app_setup_swipe_behavior', { allow_vertical_swipe: false }); }
// Старый айфон не умеет отправлять форму из скрипта: нажимаем за него спрятанную кнопку.
HTMLFormElement.prototype.requestSubmit ??= function (button) {
  const press = button || Object.assign(document.createElement('button'), { hidden: true });
  if (!button) this.append(press);
  press.click();
  if (!button) press.remove();
};
// Фото уходит сразу после съёмки, повторное нажатие не отправляет форму дважды.
document.querySelectorAll('form.auto input[type=file]').forEach(i => i.addEventListener('change', () => { if (i.files.length) i.form.requestSubmit(); }));
document.querySelectorAll('form.auto select').forEach(i => i.addEventListener('change', () => i.form.requestSubmit()));
document.addEventListener('submit', e => {
  const form = e.target;
  if (form.dataset.sent) return e.preventDefault();
  form.dataset.sent = '1';
  form.querySelectorAll('.lost').forEach(l => l.remove());
  if (form.id !== 'answer' || document.querySelector('dialog[open]')) form.querySelectorAll('.btn').forEach(b => b.classList.add('busy'));
  const label = form.querySelector('[data-wait]');
  if (label) { label.dataset.was ??= label.textContent; label.textContent = label.dataset.wait; }
  if (navigator.onLine === false) { e.preventDefault(); return unsent(form, OFFLINE); }
  if (form.enctype === 'multipart/form-data' && 'submitter' in e) { e.preventDefault(); return carry(form, e.submitter); }
  setTimeout(() => ready(form), 40000);  // страница так и не сменилась: кнопки снова живые
});
const OFFLINE = 'Нет связи. Ничего не пропало, попробуйте ещё раз';
function ready(form) {
  delete form.dataset.sent;
  form.querySelectorAll('.busy').forEach(b => b.classList.remove('busy'));
  const label = form.querySelector('[data-wait]');
  if (label?.dataset.was) label.textContent = label.dataset.was;
}
// Не дошло. Всё набранное и снятое остаётся в форме, под кнопкой видно почему.
function say(form, text) {
  form.querySelectorAll('.lost').forEach(l => l.remove());
  const line = Object.assign(document.createElement('p'), { className: 'lost', textContent: text });
  line.setAttribute('role', 'alert');
  (form.querySelector('dialog[open]') || form).append(line);
  return line;
}
function unsent(form, text) {
  ready(form);
  form.dispatchEvent(new Event('unsent'));
  const line = say(form, text);
  if (form.classList.contains('auto')) {  // снимок уже выбран, второй раз фотографировать не надо
    const again = Object.assign(document.createElement('button'), { className: 'lnk', textContent: 'Отправить ещё раз' });
    line.append(again);
  }
}
// Сервер хранит фото до 2000 точек, поэтому лишнее убираем ещё на телефоне: 5 МБ на слабой связи идут полторы минуты.
const LONG_SIDE = 2000, LIGHT = 500_000, shrunk = new WeakMap();
async function shrink(file) {
  if (file.size <= LIGHT || !window.CSS?.supports('image-orientation', 'from-image')) return file;  // старый браузер положил бы снимок набок
  if (shrunk.has(file)) return shrunk.get(file);
  const image = new Image();
  let small = file;
  try {
    image.src = URL.createObjectURL(file);
    await Promise.race([image.decode(), new Promise((_, late) => setTimeout(late, 10000))]);
    const part = Math.min(1, LONG_SIDE / Math.max(image.naturalWidth, image.naturalHeight));
    const sheet = Object.assign(document.createElement('canvas'), { width: Math.round(image.naturalWidth * part), height: Math.round(image.naturalHeight * part) });
    const pen = sheet.getContext('2d');
    pen.fillStyle = '#fff'; pen.fillRect(0, 0, sheet.width, sheet.height);
    pen.imageSmoothingQuality = 'high';
    pen.drawImage(image, 0, 0, sheet.width, sheet.height);
    const ready = await new Promise(done => sheet.toBlob(done, 'image/jpeg', .88));
    if (ready && ready.size < file.size) small = new File([ready], 'photo.jpg', { type: 'image/jpeg' });
  } catch { /* телефон не открыл свой же снимок: шлём как есть, разберётся сервер */ } finally { URL.revokeObjectURL(image.src); }
  shrunk.set(file, small);
  return small;
}
// Ответа нет, но фото могло дойти. Дошло, если задача закрылась или на карточке пункта другой снимок.
const shot = page => page.querySelector('main img.real')?.getAttribute('src');
async function landed() {
  for (const pause of [1500, 4000]) {  // сервер мог ещё сохранять
    await new Promise(done => setTimeout(done, pause));
    const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 10000);
    try {
      const now = await fetch(location.href, { signal: stop.signal, cache: 'no-store' });
      if (now.redirected) return /\/(login|enter)\b/.test(now.url) ? null : now.url;
      if (now.ok && shot(new DOMParser().parseFromString(await now.text(), 'text/html')) !== shot(document)) return now.url;
    } catch { /* связи всё ещё нет */ } finally { clearTimeout(timer); }
  }
  return null;
}
// Форма с фото. Отправляем сами: если связь оборвётся, браузер показал бы свою страницу ошибки и снимок пропал бы.
async function carry(form, button, turn = 1) {
  const data = new FormData(form), photo = data.get('photo'), stop = new AbortController(), timer = setTimeout(() => stop.abort(), 270000);
  if (button?.name) data.set(button.name, button.value);
  const cancel = form.cancel = () => stop.abort(cancel);
  try {
    if (photo?.size) data.set('photo', await shrink(photo));
    const answer = await fetch(form.action, { method: 'POST', body: data, headers: { 'X-Script': '1' }, signal: stop.signal });
    const to = answer.headers.get('X-To');
    if (to) return location.assign(to);
    if (answer.status === 503 && turn < 8) {  // фото шлют все сразу: повторяем сами, снимок у нас
      say(form, 'Сервис занят. Подождите немного, отправим сами');
      const next = setTimeout(() => carry(form, button, turn + 1), 2000 + Math.random() * 4000);
      form.cancel = () => { clearTimeout(next); dropped(form); };
      return;
    }
    const page = new DOMParser().parseFromString(await answer.text(), 'text/html');
    if (answer.status === 413 || answer.status >= 500) return unsent(form, page.querySelector('main p')?.textContent || OFFLINE);
    document.querySelector('main').replaceWith(page.querySelector('main'));  // пункт или задачу уже удалили
  } catch {
    if (stop.signal.reason === cancel) return dropped(form);
    if (!photo?.size) return unsent(form, OFFLINE);
    say(form, 'Связь оборвалась. Проверяем, дошло ли фото');
    let closed = false;
    form.cancel = () => { closed = true; dropped(form); };
    const next = await landed();
    if (closed) return;
    if (next) location.assign(next); else unsent(form, OFFLINE);
  } finally { clearTimeout(timer); }
}
// Закрыли окошко, пока фото отправлялось: дальше не шлём.
function dropped(form) {
  delete form.cancel;
  ready(form);
  form.querySelectorAll('.lost').forEach(l => l.remove());
  if (form.classList.contains('auto')) form.reset();
  form.dispatchEvent(new Event('unsent'));
}
document.querySelectorAll('dialog').forEach(d => d.addEventListener('close', () => (d.querySelector('form') || d.closest('form'))?.cancel?.()));
document.querySelectorAll('[data-open]').forEach(b => b.addEventListener('click', () => document.getElementById(b.dataset.open).showModal()));
// Шторку закрывает кнопка или нажатие мимо неё.
document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => b.closest('dialog').close()));
document.querySelectorAll('dialog').forEach(d => d.addEventListener('click', e => { if (e.target === d && e.clientY < d.getBoundingClientRect().top) d.close(); }));
// «Готово» с начатой пекарней сохраняет и её, поэтому поля проверяются.
document.querySelector('[data-done]')?.addEventListener('click', e => { e.target.formNoValidate = ![...e.target.form.querySelectorAll('input:not([type=hidden])')].some(i => i.value.trim()); });
// Логин пекарне: на телефоне через «Поделиться», на компьютере в буфер.
document.querySelectorAll('[data-invite]').forEach(b => b.addEventListener('click', async () => {
  const text = `Замечания по проверке: ${location.origin}${b.dataset.invite}\nЛогин: ${b.dataset.login}\nПароль скажет управляющий${b.dataset.bot ? `\nМожно через Telegram: ${b.dataset.bot}, кнопка «Открыть»` : ''}`;
  try {
    if (navigator.share && matchMedia('(pointer:coarse)').matches) return await navigator.share({ text });
    await navigator.clipboard.writeText(text);
    b.textContent = 'Скопировано';
  } catch (error) { if (error.name !== 'AbortError') b.textContent = 'Не вышло, перепишите логин'; }
}));
// Нажатую ссылку видно сразу, пока едет ответ: иначе кажется, что не нажалось.
document.addEventListener('click', e => { if (!e.defaultPrevented && !e.metaKey && !e.ctrlKey) e.target.closest?.('a[href]')?.classList.add('going'); });
// Кнопка «назад» телефона достаёт страницу из памяти, какой её оставили: карточка улетела, на кнопке «Отправляю». Берём свежую.
addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
// Часовой пояс новой пекарни: сроки и «сегодня» считаются по нему.
document.querySelectorAll('input[name=tz]').forEach(i => { i.value = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; });
// Быстрый выбор срока: кнопка подсвечена, пока в поле стоит её дата.
{
  const due = document.getElementById('due'), quick = document.querySelectorAll('[data-due]');
  const mark = () => quick.forEach(b => b.classList.toggle('on', b.dataset.due === due.value));
  quick.forEach(b => b.addEventListener('click', () => { due.value = b.dataset.due; mark(); }));
  if (due) {
    due.addEventListener('input', mark); mark();
    // телефон открывает календарь сам, второе открытие ему только мешает
    if (matchMedia('(pointer:fine)').matches) due.addEventListener('click', () => { try { due.showPicker(); } catch { /* старый браузер: дата набирается руками */ } });
  }
}
// Фото уже на месте: чтение даты начинается само.
document.getElementById('read')?.requestSubmit();
// Надёжность пароля видно, пока его набирают. Слабый сервер тоже не примет.
document.querySelectorAll('[data-weak]').forEach(input => {
  const meter = input.closest('label').nextElementSibling, crumbs = meter.querySelectorAll('b'), text = meter.querySelector('span'), hint = text.textContent;
  input.addEventListener('input', () => {
    const p = input.value, low = p.toLowerCase();
    const weak = new Set(low).size < 5 || /^\d+$/.test(p) || input.dataset.weak.split(' ').some(w => low.includes(w));
    const kinds = [/\p{Ll}/u, /\p{Lu}/u, /\d/, /[^\p{L}\d]/u].filter(r => r.test(p)).length;
    const [level, label] = !p ? [0, hint] : p.length < 8 ? [0, `Ещё знаков: ${8 - p.length}`]
      : weak ? [1, 'Слабый, легко подобрать'] : p.length > 11 && kinds > 1 || p.length > 9 && kinds > 2 ? [3, 'Надёжный'] : [2, 'Нормальный'];
    // крошки становятся ломтиками, а надёжный пароль собирает их в буханку
    crumbs.forEach((b, n) => b.classList.toggle('on', n < p.length));
    meter.classList.toggle('loaf', level === 3);
    text.textContent = label;
    meter.classList.toggle('bad', p.length > 7 && weak);
    input.setCustomValidity(p.length > 7 && weak ? 'Такой пароль легко подобрать. Смешайте буквы и цифры' : '');
  });
});
// Опечатка в почте: gmaul.com вместо gmail.com. Подсказываем, решает человек.
{
  const known = ['gmail.com', 'mail.ru', 'yandex.ru', 'ya.ru', 'bk.ru', 'inbox.ru', 'list.ru', 'rambler.ru', 'icloud.com', 'outlook.com', 'hotmail.com', 'yahoo.com'];
  const far = (a, b) => {
    const d = Array.from({ length: a.length + 1 }, (_, i) => [i, ...Array(b.length).fill(0)]);
    for (let j = 1; j <= b.length; j++) d[0][j] = j;
    for (let i = 1; i <= a.length; i++) for (let j = 1; j <= b.length; j++) {
      d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] !== b[j - 1]));
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d[i][j] = Math.min(d[i][j], d[i - 2][j - 2] + 1);
    }
    return d[a.length][b.length];
  };
  document.querySelectorAll('input[type=email][data-typo]').forEach(input => {
    const tip = Object.assign(document.createElement('button'), { type: 'button', className: 'typo', hidden: true });
    input.closest('label').after(tip);
    const check = () => {
      const [name, host = ''] = input.value.trim().toLowerCase().split('@');
      const near = host && !known.includes(host) && known.find(k => far(host, k) <= (k.length > 7 ? 2 : 1));
      tip.hidden = !near;
      if (near) { tip.textContent = `Исправить на ${name}@${near}`; tip.onclick = () => { input.value = `${name}@${near}`; tip.hidden = true; }; }
    };
    input.addEventListener('change', check);
    input.addEventListener('input', () => { tip.hidden = true; });
  });
}
// Подсказки под рассказом: нажатая дописывается в текст, второй раз не повторяется.
document.querySelectorAll('[data-hints]').forEach(box => {
  const text = document.getElementById(box.dataset.hints);
  box.addEventListener('click', e => {
    const word = e.target.closest('button')?.textContent;
    if (!word || text.value.toLowerCase().includes(word.toLowerCase())) return;
    const said = text.value.trimEnd();
    text.value = said + (said ? /[.!?,]$/.test(said) ? ' ' : '. ' : '') + word;
  });
});
