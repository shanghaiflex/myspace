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

  // Одни и те же ссылки остаются доступны без JS и в компактном меню.
  const sections = nav.querySelector('#sections');
  const links = [...sections.children];
  const compact = matchMedia('(max-width: 860px)');
  const home = links.find(link => link.getAttribute('href') === 'index.html');
  const health = links.find(link => link.getAttribute('href') === 'health.html');
  const library = links.filter(link => /^(films|books|mixes|lectures|reads|french)\.html$/.test(link.getAttribute('href')));
  const other = links.filter(link => link !== home && link !== health && !library.includes(link));

  function dropdown(title, items) {
    const group = document.createElement('details');
    const trigger = document.createElement('summary');
    const panel = document.createElement('div');
    group.name = 'sections';
    trigger.textContent = title;
    panel.append(...items);
    group.append(trigger, panel);
    return group;
  }
  function arrange() {
    if (compact.matches) sections.replaceChildren(dropdown('Разделы', links));
    else sections.replaceChildren(home, dropdown('Медиатека', library), health, dropdown('Ещё', other));
  }
  arrange();
  compact.addEventListener('change', arrange);

  function closeOutside(target) {
    for (const group of sections.querySelectorAll('details[open]')) {
      if (!group.contains(target)) group.open = false;
    }
  }
  document.addEventListener('click', e => closeOutside(e.target));
  document.addEventListener('focusin', e => closeOutside(e.target));
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    const group = sections.querySelector('details[open]');
    if (group) {
      group.open = false;
      group.querySelector('summary').focus();
    }
  });
});
