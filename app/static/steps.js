// Воронка: открыли, попробовали, начали заявку. Ни куки, ни чужих счётчиков, только название шага и метка из ссылки.
{
  const to = document.currentScript.dataset.to, marks = new URLSearchParams(location.search), sent = new Set();
  let source = marks.get('from') || marks.get('utm_source') || '';
  try { source ? sessionStorage.setItem('from', source) : source = sessionStorage.getItem('from') || ''; } catch { /* хранилище закрыто: метка останется только на этой странице */ }
  const step = name => {
    if (sent.has(name)) return;
    sent.add(name);
    fetch(to, { method: 'POST', body: new URLSearchParams({ name, source }), keepalive: true }).catch(() => {});
  };
  step('open');
  document.addEventListener('click', e => { const it = e.target.closest?.('[data-step]'); if (it) step(it.dataset.step); });
  document.addEventListener('step', e => step(e.detail));  // смахнули карточку, а не нажали
  document.addEventListener('focusin', e => { if (e.target.closest?.('[data-lead]')) step('form'); });
  document.querySelectorAll('[data-lead] input[name=source]').forEach(i => { i.value = source; });
}
