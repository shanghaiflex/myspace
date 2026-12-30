// В BoW за переходы отвечают родные табы. Поиск и фильтры остаются в самом разделе.
document.documentElement.classList.add(window.BoW ? 'bow' : 'has-menu');

// Если внешняя обложка недоступна, оставляем скетч из темы.
document.addEventListener('error', event => {
  const image = event.target;
  if (!(image instanceof HTMLImageElement)) return;
  if (image.matches('#heroCover > img, .rec .cv > img, .item .img > img')) image.remove();
  else if (image.matches('.grid .cover > img, .grid .poster > img')) {
    image.parentElement.classList.add('missing-art');
    image.remove();
  }
}, true);

document.addEventListener('DOMContentLoaded', () => {
  const nav = document.querySelector('.nav');
  if (!nav) return;
  if (window.BoW) {
    nav.closest('.bar').remove();
    return;
  }

  // Без JS ссылки остаются видимыми. На узком экране открываем их по кнопке.
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = 'Разделы';
  button.setAttribute('aria-controls', 'sections');
  const expand = open => button.setAttribute('aria-expanded', String(open));
  expand(false);
  nav.insertBefore(button, nav.querySelector('#sections'));
  button.addEventListener('click', () => expand(button.getAttribute('aria-expanded') !== 'true'));
  document.addEventListener('click', e => {
    if (!nav.contains(e.target)) expand(false);
  });
  nav.addEventListener('keydown', e => {
    if (e.key === 'Escape' && button.getAttribute('aria-expanded') === 'true') {
      expand(false);
      button.focus();
    }
  });
  nav.addEventListener('focusout', e => {
    if (e.relatedTarget && !nav.contains(e.relatedTarget)) expand(false);
  });
});
