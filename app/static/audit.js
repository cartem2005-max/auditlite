// Карточка: свайп вправо «Да», влево «Нет». Без скрипта работают те же кнопки формы.
const $ = s => document.querySelector(s);
const form = $('#answer'), card = $('.card.can'), stack = $('.stack');
const no = $('#no'), need = $('#need');
let busy = false;

function send(answer) {
  form.requestSubmit(form.querySelector(`button[name=answer][value=${answer}]`));
}

function settle() {
  if (!card) return;
  busy = false;
  card.classList.add('home');
  card.style.transform = '';
  stack.style.setProperty('--p', 0);
  card.querySelectorAll('.veil').forEach(v => { v.style.opacity = 0; });
}

function choose(answer) {
  if (busy) return;
  if (answer === 'yes' && need) { settle(); return need.showModal(); }
  busy = true;
  card.classList.remove('drag', 'home');
  const side = answer === 'no' ? -1 : 1;
  if (answer !== 'na') card.querySelector(answer === 'no' ? '.veil.n' : '.veil.y').style.opacity = 1;
  stack.style.setProperty('--p', 1);
  card.style.transform = answer === 'na' ? 'translateY(-120%)' : `translateX(${side * 135}%) rotate(${side * 14}deg)`;
  // ответ уходит, пока карточка ещё летит: на медленной связи ждать меньше
  setTimeout(() => (answer === 'no' && no ? no.showModal() : send(answer)), 200);
}

if (card) {
  let x0, y0, t0, dx = 0, on = false, armed = false;
  card.addEventListener('pointerdown', e => {
    if (e.target.closest('button')) return;  // «Убрать фото» лежит на карточке
    if (!e.isPrimary && on) { on = false; return settle(); }  // второй палец: это щипок, а не ответ
    if (busy || e.button || !e.isPrimary) return;
    [x0, y0, t0, dx, on] = [e.clientX, e.clientY, e.timeStamp, 0, true];
    card.setPointerCapture(e.pointerId);
    card.classList.add('drag');
    card.classList.remove('home');
  });
  card.addEventListener('pointermove', e => {
    if (!on || !e.isPrimary) return;
    dx = e.clientX - x0;
    const p = Math.min(1, Math.abs(dx) / (card.offsetWidth * .42)), shade = Math.min(1, p * 1.7);
    card.style.transform = `translate(${dx}px,${(e.clientY - y0) * .12}px) rotate(${dx / card.offsetWidth * 13}deg)`;
    stack.style.setProperty('--p', p);
    // порог пройден, можно отпускать: слово подпрыгивает, телефон чуть вздрагивает
    const ready = Math.abs(dx) > card.offsetWidth * .3;
    if (ready !== armed) { armed = ready; card.querySelectorAll('.veil').forEach(v => v.classList.toggle('ready', ready)); if (ready) navigator.vibrate?.(8); }
    card.querySelector('.veil.y').style.opacity = dx > 0 ? shade : 0;
    card.querySelector('.veil.n').style.opacity = dx < 0 ? shade : 0;
  });
  const drop = e => {
    if (!on) return;
    on = false;
    card.classList.remove('drag');
    const speed = Math.abs(dx) / Math.max(1, e.timeStamp - t0);
    if (e.type === 'pointerup' && (Math.abs(dx) > card.offsetWidth * .3 || (speed > .55 && Math.abs(dx) > 40))) choose(dx > 0 ? 'yes' : 'no');
    else settle();
  };
  card.addEventListener('pointerup', drop);
  card.addEventListener('pointercancel', drop);
  document.querySelectorAll('[data-answer]').forEach(b => b.addEventListener('click', e => { e.preventDefault(); choose(b.dataset.answer); }));
  addEventListener('keydown', e => {
    if (e.repeat || document.querySelector('dialog[open]') || /INPUT|TEXTAREA/.test(e.target.tagName)) return;
    if (e.key === 'ArrowLeft') choose('no');
    if (e.key === 'ArrowRight') choose('yes');
  });
}
no?.addEventListener('close', settle);
form.addEventListener('unsent', () => { if (!document.querySelector('dialog[open]')) settle(); else no.addEventListener('close', settle); });
$('#create')?.addEventListener('click', () => {
  if (!form.reportValidity()) return;
  if (need && !no.querySelector('input[type=file]').files.length) {
    $('#picked').textContent = 'Сначала снимите фото';
    return $('#shot').classList.add('want');
  }
  no.removeEventListener('close', settle); send('no');
});
no?.querySelector('input[type=file]')?.addEventListener('change', e => { $('#picked').textContent = e.target.files.length ? 'Фото приложено' : need ? 'Нужно фото' : 'Приложить фото'; $('#shot').classList.remove('want'); });
