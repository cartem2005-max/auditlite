// Фото уходит сразу после съёмки, повторное нажатие не отправляет форму дважды.
document.querySelectorAll('form.auto input[type=file]').forEach(i => i.addEventListener('change', () => { if (i.files.length) i.form.requestSubmit(); }));
document.querySelectorAll('form.auto select').forEach(i => i.addEventListener('change', () => i.form.requestSubmit()));
document.addEventListener('submit', e => {
  if (e.target.dataset.sent) return e.preventDefault();
  e.target.dataset.sent = '1';
  e.target.querySelectorAll('.btn').forEach(b => b.classList.add('busy'));
  const label = e.target.querySelector('[data-wait]');
  if (label) label.textContent = label.dataset.wait;
});
addEventListener('pageshow', () => document.querySelectorAll('form[data-sent]').forEach(f => { delete f.dataset.sent; f.querySelectorAll('.busy').forEach(b => b.classList.remove('busy')); }));
// Быстрый выбор срока: кнопка подсвечена, пока в поле стоит её дата.
{
  const due = document.getElementById('due'), quick = document.querySelectorAll('[data-due]');
  const mark = () => quick.forEach(b => b.classList.toggle('on', b.dataset.due === due.value));
  quick.forEach(b => b.addEventListener('click', () => { due.value = b.dataset.due; mark(); }));
  if (due) { due.addEventListener('input', mark); mark(); }
}
// Фото уже на месте: чтение даты начинается само.
document.getElementById('read')?.requestSubmit();
