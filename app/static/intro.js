// Заставка: один раз за вкладку, нажатие пропускает.
{
  const intro = document.getElementById('intro');
  let seen = false;
  try { seen = sessionStorage.getItem('intro') === '1'; sessionStorage.setItem('intro', '1'); } catch { /* приватный режим */ }
  const gone = () => intro.remove();
  if (seen || matchMedia('(prefers-reduced-motion:reduce)').matches) gone();
  else {
    const leave = () => { intro.classList.add('go'); setTimeout(gone, 800); };
    const timer = setTimeout(leave, 1900);
    intro.addEventListener('click', () => { clearTimeout(timer); leave(); });
  }
}
