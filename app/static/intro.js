// Заставка: один раз за вкладку, нажатие сразу переводит к первой странице.
{
  const main = document.querySelector('main');
  const intro = document.getElementById('intro');
  const land = document.querySelector('.land');
  const ZOOM = 2065; // мс, отсюда экран телефона начинает расти
  let seen = false;
  try { seen = sessionStorage.getItem('intro') === '1'; sessionStorage.setItem('intro', '1'); } catch { /* приватный режим */ }

  const size = () => {
    const w = main.clientWidth, h = main.clientHeight;
    // витрина 390×844 закрывает экран, на низком экране чуть меньше, чтобы полки влезли по высоте
    const s = Math.max(w * 0.85 / 390, Math.min(Math.max(w / 390, h / 844), h / 690));
    // телефон ровно вдвое меньше страницы, иначе в конце они не совпадут
    intro.style.setProperty('--s', s);
    intro.style.setProperty('--pw', `${w / 2 / s}px`);
    intro.style.setProperty('--ph', `${h / 2 / s}px`);
  };
  const stop = () => { intro.remove(); main.classList.remove('playing'); removeEventListener('resize', size); };

  if (seen || matchMedia('(prefers-reduced-motion:reduce)').matches) stop();
  else {
    size();
    addEventListener('resize', size);
    land.addEventListener('animationend', e => { if (e.animationName === 'intro-land') stop(); });
    intro.addEventListener('click', () => {
      for (const a of [intro, land].flatMap(el => el.getAnimations({ subtree: true })))
        if (a.animationName?.startsWith('intro-') && a.currentTime < ZOOM) a.currentTime = ZOOM;
    });
  }
}
