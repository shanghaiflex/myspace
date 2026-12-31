// Home, Well-being and the reading pages share the same private journal.
(() => {
  const page = document.body.dataset.page;
  const esc = x => String(x ?? '').replace(/[&<>"']/g, c =>
    ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
  const button = (action, text, cls = '') => `<button type="button" class="${cls}" data-do="${action}">${esc(text)}</button>`;
  const human = d => d.slice(8) + '.' + d.slice(5, 7);
  async function api(route, body) {
    const response = await fetch('/api/' + route, body ?
      {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body), keepalive: true} :
      {cache: 'no-store'});
    if (!response.ok) throw new Error('Не удалось сохранить. Попробуй ещё раз.');
    return response.json();
  }
  function warn(root, message) {
    let area = root.querySelector('[role=alert]');
    if (!area) {
      area = document.createElement('p');
      area.setAttribute('role', 'alert');
      root.append(area);
    }
    area.textContent = message;
  }

  async function training(root) {
    let data = await api('training'), edit = null, busy = false, expanded = page === 'health';
    const name = k => ({crossCountrySkiing:'Лыжи', tennis:'Теннис'})[k] || (data.kinds[k][0].toUpperCase() + data.kinds[k].slice(1));
    const find = (day, kind) => data.rows.find(r => r.day === day && r.kind === kind);
    function activity() {
      if (!data.sports) return '';
      const {tennis, crossCountrySkiing: ski} = data.sports;
      const frequency = s => (s.n28 ? `${s.n7 || 'нет отметок'} за 7 дней · ${s.n28} за 28 дней` : 'нет отметок за 28 дней')
        + (s.last ? ` · последняя отметка ${human(s.last)}` : '');
      const line = (kind, text) => `<p class="muted"><strong>${esc(name(kind))}</strong> · ${esc(text)}</p>`;
      let html = line('tennis', frequency(tennis));
      if (page === 'health') {
        if (ski.last || [12, 1, 2, 3].includes(Number(data.day.slice(5, 7))))
          html += line('crossCountrySkiing', frequency(ski));
        for (const k of ['running', 'cycling', 'swimming']) {
          if (data.sports[k].measured) html += line(k, data.sports[k].measured);
        }
      }
      return html;
    }
    function draw() {
      const current = data.day === data.today;
      const label = current ? 'Спорт' : human(data.day);
      const pick = k => {
        const known = find(data.day, k)?.confirmed || data.watch.includes(k);
        return button('quick-' + k, (known ? '✓ ' : '+ ') + name(k), known ? 'picked' : '');
      };
      const prompt = data.pending[0];
      const details = edit && find(edit.day, edit.kind);
      const suggestion = edit && edit.kind !== 'tennis' && data.tips[edit.kind];
      const measured = edit && (details?.watch || (data.day === edit.day && data.watch.includes(edit.kind)));
      const recent = data.rows.filter(r => expanded || (r.day === data.day && r.confirmed));
      root.innerHTML = `<div class="jrow">
        <strong>${label}</strong>${pick('crossCountrySkiing')}${pick('tennis')}
        ${button('toggle', expanded ? 'Свернуть' : 'Другое / дата', 'plain')}
        <a class="muted" href="health.html">${data.count ? 'Отмечено за 7 дней · ' + data.count : 'Нет отметок за 7 дней'}</a></div>
        ${expanded ? `<div class="jrow">
          <label>Дата <input aria-label="Дата тренировки" type="date" value="${data.day}" max="${data.today}"></label>
          ${!current ? button('today', 'Сегодня') : ''}
          <select aria-label="Вид спорта"><option value="">Добавить занятие…</option>${Object.keys(data.kinds).map(k =>
            `<option value="${k}">${name(k)}</option>`).join('')}</select>
          </div>` : ''}
        ${prompt && !edit ? `<div class="jrow"><span>В календаре ${human(prompt.day)} · ${esc(data.kinds[prompt.kind])}. Было?</span>
          ${button('yes','Да')}${button('skip','Нет')}${button('hide','Позже','plain')}</div>` : ''}
        ${!edit ? activity() : ''}
        ${!edit && current && data.tips.crossCountrySkiing ?
          `<p class="muted">Лыжи · ${esc(data.tips.crossCountrySkiing.tip)}</p>` : ''}
        ${edit ? `<form>
          <div class="jrow"><strong>${name(edit.kind)} · ${human(edit.day)}</strong>
          <span class="muted">${measured ? 'Есть запись часов' : details?.confirmed ? 'Отмечено вручную' : 'Ручная отметка'}</span></div>
          ${suggestion && suggestion.day !== edit.day ? `<p>В прошлый раз · ${esc(suggestion.tip)}</p>` : ''}
          <div class="jrow"><input name="minutes" type="number" min="1" max="1440" inputmode="numeric" placeholder="Минуты" aria-label="Минуты" value="${details?.minutes ?? ''}">
          <input name="tip" maxlength="400" value="${esc(details?.tip)}" placeholder="Что запомнить к следующему разу?" aria-label="Подсказка тренера"></div>
          ${measured ? `<label><input type="checkbox" name="separate" ${details?.separate ? 'checked' : ''}> Это ещё одна тренировка в тот же день</label>
          <p class="muted">При совпадении используем время и показатели часов.</p>` : ''}
          <div class="jrow"><button class="picked" type="submit">Сохранить</button>${button('close','Закрыть','plain')}
          ${details ? button('remove','Убрать отметку','plain') : ''}</div>
          </form>` : recent.map(r =>
          `<div class="jrow"><span>${human(r.day)} · ${name(r.kind)} · ${!r.confirmed ? 'пропущено' : r.watch && !r.separate ? 'с часами' :
            r.minutes ? r.minutes + ' мин вручную' : 'вручную'}</span>${button('edit-' + data.rows.indexOf(r), 'Изменить', 'plain')}</div>`).join('')}`;
      root.hidden = false;
    }
    async function run(fn) {
      if (busy) return;
      busy = true;
      try { await fn(); draw(); } catch (e) { warn(root, e.message); } finally { busy = false; }
    }
    async function refresh(day) { data = await api('training?day=' + encodeURIComponent(day)); }
    async function save(entry, action, extra = {}) {
      await api('training', {day: entry.day, kind: entry.kind, action, ...extra});
      edit = null;
      await refresh(data.day);
      if (page === 'health') document.dispatchEvent(new Event('training-changed'));
    }
    root.addEventListener('change', e => {
      const el = e.target;
      if (el.type === 'date' && el.value) run(async () => { await refresh(el.value); edit = null; });
      if (el.tagName === 'SELECT' && el.value) { edit = {day: data.day, kind: el.value}; draw(); }
    });
    root.addEventListener('click', e => {
      const act = e.target.dataset.do;
      if (!act) return;
      run(async () => {
        if (act === 'toggle') expanded = !expanded;
        if (act === 'today') { await refresh(data.today); edit = null; }
        if (act === 'close') edit = null;
        if (act === 'remove') await save(edit, 'remove');
        if (act === 'hide') data.pending.shift();
        if (act === 'yes' || act === 'skip') await save(data.pending[0], act === 'yes' ? 'save' : 'skip');
        if (act.startsWith('edit-')) edit = data.rows[Number(act.slice(5))];
        if (act.startsWith('quick-')) {
          const kind = act.slice(6), day = data.day;
          if (!find(day, kind)?.confirmed && !data.watch.includes(kind)) {
            await save({kind, day}, 'save');
            if (kind === 'tennis') return;
          }
          edit = {day, kind};
        }
      });
    });
    root.addEventListener('submit', e => {
      e.preventDefault();
      const f = e.target.elements;
      run(() => save(edit, 'save', {minutes: f.minutes.value ? Number(f.minutes.value) : null,
        tip: f.tip.value, separate: !!f.separate?.checked}));
    });
    draw();
  }


  const canSpeak = window.speechSynthesis && window.SpeechSynthesisUtterance;
  let playing;
  function stopSpeech() {
    if (!playing) return;
    playing.el.textContent = playing.label;
    playing = null;
    speechSynthesis.cancel();
  }
  function speak(root, el, text, lang) {
    const same = playing?.el === el;
    stopSpeech();
    if (same) return false;
    const speech = new SpeechSynthesisUtterance(text);
    speech.lang = lang;
    speech.rate = .88;
    speech.onend = speech.onerror = event => {
      if (playing?.speech !== speech) return;
      el.textContent = playing.label;
      playing = null;
      if (event.type === 'error') warn(root, 'Озвучка недоступна на этом устройстве');
    };
    playing = {el, label: el.textContent, speech};
    el.textContent = '■ Стоп';
    speechSynthesis.speak(speech);
    return true;
  }
  window.addEventListener('pagehide', stopSpeech);

  async function guide(root) {
    const route = 'reading/guide';
    let data = await api(route), busy = false;
    if (!data.id) return;
    let open = location.hash === '#guide';
    // BoW keeps a separate web view alive for each tab. Broadcast only a change signal.
    const channel = window.BroadcastChannel && new BroadcastChannel('reading-guide');
    async function refresh() {
      const previous = data;
      const latest = await api(route).catch(() => null);
      if (!latest?.id || busy || previous !== data) return;
      if (latest.id === data.id && latest.pos === data.pos && latest.paused === data.paused) return;
      if (playing && root.contains(playing.el)) stopSpeech();
      data = latest;
      draw();
    }
    if (channel) channel.onmessage = refresh;
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) refresh();
    });
    function draw() {
      root.hidden = page === 'index' && data.paused;
      const {steps, pos, paused} = data, step = steps[pos];
      const options = steps.map((s, i) =>
        `<option value="${i}" ${i === pos ? 'selected' : ''}>${i+1}. ${esc(s.label)}</option>`).join('');
      root.innerHTML = `<div class="jrow">
        <strong>${esc(data.title)}</strong>
        ${button('toggle', open ? 'Свернуть' : pos ? 'Продолжить →' : 'Открыть →', 'plain')}</div>
        ${!open ? `<div class="muted">${esc(step.label)} · ${esc(step.time)}</div>` : `
        <div class="jrow"><select aria-label="Выбрать фрагмент">${options}</select>
          <span class="muted">${esc(step.time)}</span></div>
        <h2 tabindex="-1">${esc(step.title)}</h2>
        <p class="muted">${esc(step.where)}</p>
        <p class="passage">${esc(step.body)}</p>
        <p><b>${esc(step.ask)}</b></p>
        <details><summary>Подсказка</summary><p class="meaning">${esc(step.hint)}</p></details>
        ${step.fr ? `<p class="passage" lang="fr">${esc(step.fr)}</p><div class="muted">${esc(step.ru)}</div>` : ''}
        <div class="jrow">
          ${canSpeak ? button('listen', '▶ Слушать') : ''}
          ${canSpeak && step.fr ? button('listen-fr', '▶ Français') : ''}
          ${step.url ? `<a href="${esc(step.url)}" target="_blank" rel="noopener noreferrer">${esc(step.link)} ↗</a>` : ''}
        </div>
        <div class="jrow">
          ${pos ? button('prev', 'Назад') : ''}
          ${pos + 1 < steps.length ? button('next', steps[pos+1].label + ' →', 'picked') : button('toggle', 'Закрыть разбор', 'picked')}
        </div>
        <div class="jrow jfoot">${button(paused ? 'resume' : 'pause', paused ? 'Вернуть на главную и в советы' : 'Убрать с главной и из советов', 'plain')}</div>`}`;
    }
    async function move(action, n) {
      if (busy) return;
      busy = true;
      stopSpeech();
      try {
        data = await api(route, {id: data.id, action, n});
        draw();
        channel?.postMessage('changed');
        if (action === 'position') {
          root.scrollIntoView({block: 'start'});
          root.querySelector('h2').focus({preventScroll:true});
        }
      } catch (err) {
        root.querySelector('select').value = data.pos;
        warn(root, err.message);
      } finally { busy = false; }
    }
    root.addEventListener('change', e => {
      if (e.target.matches('select')) move('position', Number(e.target.value));
    });
    root.addEventListener('click', e => {
      const el = e.target.closest('[data-do]');
      if (!el || busy) return;
      const act = el.dataset.do, step = data.steps[data.pos];
      if (act === 'toggle') {
        stopSpeech();
        open = !open;
        if (!open && location.hash === '#guide') history.replaceState(null, '', location.pathname + location.search);
        draw();
      } else if (act === 'listen-fr') speak(root, el, step.frAudio || step.fr, 'fr-FR');
      else if (act === 'listen') {
        const parts = [step.title, step.where, step.body, step.ask];
        if (root.querySelector('details').open) parts.push(step.hint);
        speak(root, el, parts.join(' '), 'ru-RU');
      } else if (act === 'next' || act === 'prev') move('position', data.pos + (act === 'next' ? 1 : -1));
      else move(act);
    });
    window.addEventListener('hashchange', () => {
      if (location.hash !== '#guide') return;
      if (!open) { open = true; draw(); }
      root.scrollIntoView({block: 'start'});
    });
    draw();
    if (open) root.scrollIntoView({block: 'start'});
  }

  async function reading(root) {
    let lesson = await api('reading');
    if (!lesson.id) return;
    document.body.classList.add('has-reading');
    let part = page === 'french' || (page === 'index' && lesson.teacher) ? 'fr' : 'text';
    function preferredPhrase() {
      const ready = lesson.fr.findIndex((bit, n) => lesson.marks.includes('phrase-fr-' + n) && !lesson.marks.includes('used-fr-' + n));
      if (ready !== -1) return ready;
      return lesson.marks.includes('used-fr-0') ? 1 : 0;
    }
    let phrase = preferredPhrase(), open = page !== 'index', translated = false, busy = false;
    const index = () => part === 'fr' ? phrase : lesson.pos;
    const marked = (action, n = index()) => lesson.marks.includes(`${action}-${part}-${n}`);
    const record = (action, n = index()) => api('reading', {id: lesson.id, part, action, n});
    const log = action => record(action).catch(() => warn(root, 'Отметка не сохранилась'));
    function draw() {
      const fr = part === 'fr', n = index(), units = lesson[part], bit = units[n];
      const last = n === units.length - 1;
      const source = fr && bit.source ? bit : lesson;
      const link = `<a href="${esc(source.url)}" data-do="original" target="_blank" rel="noopener noreferrer">Оригинал ↗</a>`;
      const archive = lesson.archive.length > 1 ? `<select aria-label="Темы прошлых недель" id="topics">${lesson.archive.map(
        a => `<option value="${esc(a.id)}" ${lesson.id === a.id ? 'selected' : ''}>${esc(a.title)}</option>`).join('')}</select>` : '';
      const fold = lesson.status === 'later' || lesson.status === 'dismiss';
      root.innerHTML = fold ? `<div class="jrow"><span class="muted">${lesson.status === 'later' ? 'Отложено до завтра' : 'Тема скрыта'} · ${esc(lesson.source)}</span>
        ${button('restore','Вернуть','plain')}${archive}</div>` :
        `<div class="jrow"><strong>${fr ? 'К уроку французского' : 'Чтение недели'}</strong>
          <span class="muted">${esc(source.source)} · ${n + 1} из ${units.length}</span>
          ${button('switch', fr ? 'К статье' : 'По-французски', 'plain')}</div>
        <h2>${esc(source.hook)}</h2>
        <p class="passage" lang="${fr ? 'fr' : 'en'}">${esc(bit.original)}</p>
        ${translated || marked('hard') ? `<p class="meaning">${esc(bit.ru)}</p>` : ''}
        <div class="jrow">
          ${!open ? button('start', fr ? 'Попробовать · 30 с' : n ? 'Продолжить' : 'Начать · 30 с', 'picked') : ''}
          ${canSpeak ? button('audio', '▶ Слушать') : ''}
          ${!marked('hard') ? button('translation', translated ? 'Скрыть перевод' : 'Перевод') : ''}${link}</div>
        ${open ? `<p>${esc(bit.ask)}</p>
          ${fr && bit.phrase ? `<p lang="fr" class="meaning">${esc(bit.phrase)}</p>` : ''}
          <div class="jrow">
            ${n ? button('prev', 'Назад') : ''}
            ${fr ? button('phrase',marked('phrase') ? '✓ К уроку' : 'Взять на урок', 'picked') +
              button('used',marked('used') ? '✓ Пригодилось' : 'Пригодилось') :
              button('fragment',marked('fragment') ? '✓ Прочёл отрывок' : 'Прочёл отрывок','picked')}
            ${!last ? button('next', fr ? 'Вторая фраза →' : n === 0 ? 'Дальше · 2 мин →' : 'Дальше →') : ''}
          </div>
          ${fr && bit.source ? '' : `<p class="muted">${fr ? 'Упражнение по мотивам статьи. ' : ''}${esc(lesson.bridge)}</p>`}
          <div class="jrow"><span class="muted">${fr && bit.source ? '' : esc(lesson.title)}</span>
          ${!fr && (last || marked('original',0) || marked('finished',0)) ? button('finished',marked('finished',0) ? '✓ Статья прочитана' : 'Прочёл всю статью') : ''}</div>` : ''}
        <div class="jrow jfoot">${button('hard',marked('hard') ? 'С переводом' : 'Сложно', 'plain')}
          ${button('later','Завтра','plain')}${button('dismiss','Неинтересно','plain')}${archive}</div>`;
      root.hidden = false;
    }
    const seen = new Set();
    function visible() {
      const bounds = root.getBoundingClientRect();
      if (document.visibilityState === 'visible' && !lesson.status && !seen.has(lesson.id + part) &&
          bounds.top < window.innerHeight && bounds.bottom > 0) {
        seen.add(lesson.id + part);
        log('view');
      }
    }
    root.addEventListener('change', async e => {
      if (e.target.id !== 'topics') return;
      stopSpeech();
      try {
        lesson = await api('reading?id=' + encodeURIComponent(e.target.value));
        translated = false;
        phrase = preferredPhrase();
        draw(); visible();
      } catch (err) { warn(root, 'Тема не загрузилась'); }
    });
    root.addEventListener('click', async e => {
      const el = e.target.closest('[data-do]');
      if (!el) return;
      const act = el.dataset.do;
      if (act === 'original') { log(act); return; }
      if (busy) return;
      if (act === 'audio') {
        if (speak(root, el, lesson[part][index()].original, part === 'fr' ? 'fr-FR' : 'en-US')) log(act);
        return;
      }
      stopSpeech();
      busy = true;
      try {
        if (act === 'switch') {
          part = part === 'text' ? 'fr' : 'text'; open = true;
          if (!lesson.status) lesson = await record('start');
        } else if (act === 'next' || act === 'prev') {
          const n = index() + (act === 'next' ? 1 : -1);
          if (part === 'fr') { phrase = n; lesson = await record('start'); }
          else lesson = await record('position', n);
        } else if (act === 'translation') {
          if (!translated) log(act);
        } else {
          if (act === 'start' || act === 'hard') open = true;
          lesson = await record(act);
          if (['finished','later','dismiss','restore'].includes(act)) {
            document.dispatchEvent(new Event('reading-changed'));
          }
        }
        translated = act === 'translation' ? !translated : ['fragment','used','phrase'].includes(act) && translated;
        draw(); visible();
      } catch (err) { warn(root, err.message); } finally { busy = false; }
    });
    draw();
    if ('IntersectionObserver' in window) new IntersectionObserver(visible, {threshold: .2}).observe(root);
    document.addEventListener('visibilitychange', visible);
    visible();
  }
  function mount() {
    for (const fn of [training, reading, guide]) {
      const root = document.getElementById(fn.name);
      if (!root || root.dataset.mounted) continue;
      root.dataset.mounted = '1';
      fn(root).catch(() => {
        if (page !== 'index') { root.hidden = false; warn(root, 'Журнал недоступен. Обнови страницу чуть позже.'); }
      });
    }
  }
  document.addEventListener('journal-ready', mount);
  mount();
})();
