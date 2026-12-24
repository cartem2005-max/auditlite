// Кто открыл сервис, Telegram кладёт в адрес после решётки. Отдаём это серверу, он проверит подпись.
const form = document.getElementById('tg');
const data = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData');
if (data) {
  form.data.value = data;
  form.requestSubmit();
} else {
  document.getElementById('tgsay').textContent = 'Откройте из бота';
  document.getElementById('tgno').hidden = false;
}
