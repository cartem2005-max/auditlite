// Заставка: один раз за вкладку, нажатие её пропускает.
{
  const main = document.querySelector('main'), intro = document.getElementById('intro'), land = document.querySelector('.land');
  const END = 2700; // мс, вся заставка
  const SNAPS = [680, 1120, 1560]; // снимки: просрочка, крошки, плесень
  // Где телефон в эти моменты: время, x, y, наклон, размер. Между точками идёт плавно, без остановок.
  const PATH = [[0, -60, 700, -12, 1], [680, 82, -198, 4, 1], [1120, -82, 20, -4, 1], [1560, 81, 184, 3, 1], [2020, 0, 0, 0, 1], [END, 0, 0, 0, 2]];
  let seen = false;
  try { seen = sessionStorage.getItem('intro') === '1'; sessionStorage.setItem('intro', '1'); } catch { /* приватный режим */ }

  // разгон и торможение без рывка: скорость и ускорение в каждой точке равны нулю
  const soft = p => p * p * p * (p * (6 * p - 15) + 10);
  const at = t => {
    const i = Math.max(1, PATH.findIndex(p => p[0] >= t)), a = PATH[i - 1], b = PATH[i];
    const k = soft((t - a[0]) / (b[0] - a[0]));
    return a.slice(1).map((v, n) => v + (b[n + 1] - v) * k);
  };
  const stop = () => { intro.remove(); main.classList.remove('playing', 'warming', 'shown'); };

  const frame = () => new Promise(r => requestAnimationFrame(r));

  const play = async () => {
    const w = main.clientWidth, h = main.clientHeight;
    // витрина 390×844 закрывает экран, на низком экране чуть меньше, чтобы полки влезли по высоте
    const s = Math.max(w * 0.85 / 390, Math.min(Math.max(w / 390, h / 844), h / 690));
    // телефон ровно вдвое меньше страницы, иначе в конце они не совпадут
    for (const [name, value] of [['--s', s], ['--pw', `${w / 2 / s}px`], ['--ph', `${h / 2 / s}px`]]) intro.style.setProperty(name, value);

    const run = (el, frames) => el.animate(frames, { duration: END, fill: 'both' });
    const find = sel => intro.querySelectorAll(sel);
    const show = (el, from, to, a = 0, b = 1) => run(el, [{ opacity: a }, { offset: from / END, opacity: a, easing: 'ease-in-out' }, { offset: to / END, opacity: b }, { opacity: b }]);
    const path = make => Array.from({ length: 105 }, (_, i) => ({ offset: i / 104, transform: make(...at(i / 104 * END)) }));

    run(find('.phone')[0], path((x, y, r, k) => `translate(${x}px, ${y}px) rotate(${r}deg) scale(${k})`));
    // картинка на экране едет навстречу телефону, поэтому стоит на месте
    run(find('.lite')[0], path((x, y, r) => `rotate(${-r}deg) translate(${-x}px, ${-y}px)`));
    // первая страница едет вместе с телефоном и вырастает из его экрана
    const finish = run(land, path((x, y, r, k) => `translate(${x * s}px, ${y * s}px) rotate(${r}deg) scale(${k / 2})`));
    show(land, 1720, 1980);
    show(find('.dark')[0], 0, 420);
    show(find('.paper')[0], 2400, 2640);

    SNAPS.forEach((t, i) => {
      const o = ms => (t + ms) / END;
      for (const el of find(`.h${i + 1}`)) run(el, [{ opacity: 0, transform: 'scale(1.18)' }, { offset: o(-170), opacity: 0, transform: 'scale(1.18)', easing: 'cubic-bezier(.22,1,.36,1)' }, { offset: o(90), opacity: 1, transform: 'none' }, { opacity: 1, transform: 'none' }]);
      run(find('.isl i')[i], [{ opacity: 0, transform: 'scale(.4)' }, { offset: o(0), opacity: 0, transform: 'scale(.4)', easing: 'cubic-bezier(.22,1,.36,1)' }, { offset: o(220), opacity: 1, transform: 'none' }, { opacity: 1, transform: 'none' }]);
    });
    const each = (rest, frames) => [rest, ...SNAPS.flatMap(t => frames.map(([ms, f]) => ({ offset: (t + ms) / END, easing: 'ease-in-out', ...f }))), rest];
    run(find('.blink')[0], each({ opacity: 0 }, [[-40, { opacity: 0 }], [20, { opacity: .32 }], [170, { opacity: 0 }]]));
    run(find('.cam i')[0], each({ transform: 'none' }, [[-90, { transform: 'none' }], [0, { transform: 'scale(.8)' }], [170, { transform: 'none' }]]));

    // Прогон: показываем видеокарте главные моменты, пока экран почти прозрачный.
    // Иначе она готовит эффекты прямо посреди заставки, и та замирает.
    const all = main.getAnimations({ subtree: true });
    all.forEach(a => a.pause());
    for (const t of [300, 640, 690, 760, 900, 1140, 1580, 1800, 2020, 2350, 2500, 2660, 0]) {
      all.forEach(a => { a.currentTime = t; });
      await frame();
      await frame(); // один кадр видеокарта может пропустить
    }
    if (!intro.isConnected) return;
    main.classList.replace('warming', 'shown');
    all.forEach(a => a.play());
    finish.onfinish = stop;

    const skip = () => {
      finish.onfinish = null;
      land.getAnimations().forEach(a => a.cancel());
      land.animate({ opacity: [0, 1], borderRadius: ['0', '0'] }, { duration: 220, easing: 'ease-out' }).onfinish = stop;
    };
    intro.addEventListener('click', skip, { once: true });
    addEventListener('resize', () => { if (main.clientWidth !== w && intro.isConnected) stop(); });
  };

  if (seen || performance.now() > 3500 || matchMedia('(prefers-reduced-motion:reduce)').matches) stop();  // приехали поздно: страница уже открыта, прятать её снова не надо
  else {
    main.classList.add('warming');
    // ждём шрифт и первый нарисованный кадр, иначе начало проскакивает
    const font = Promise.race([document.fonts.load('600 18px Onest'), new Promise(r => setTimeout(r, 600))]).catch(() => {});
    font.then(frame).then(frame).then(play).catch(stop);
  }
}
