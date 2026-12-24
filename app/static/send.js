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
  if (e.target.dataset.sent) return e.preventDefault();
  e.target.dataset.sent = '1';
  if (e.target.id !== 'answer' || document.querySelector('dialog[open]')) e.target.querySelectorAll('.btn').forEach(b => b.classList.add('busy'));
  const label = e.target.querySelector('[data-wait]');
  if (label) label.textContent = label.dataset.wait;
});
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
