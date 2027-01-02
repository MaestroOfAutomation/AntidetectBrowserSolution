// The widths of the columns of each '[data-table]' stand in a style of their own: the rows that come
// every second draw the cells again and leave it alone.
const tableColumns = (() => {
  const lookByTable = LOOK_BY_TABLE;
  const styleByTable = {};
  const titlesByTable = new WeakMap();
  const spaceByTable = new WeakMap();
  const needsByTable = new WeakMap();
  const narrowest = 48;
  const widest = 1600;
  // A column without a width of its own takes the rest of the window, but never less than this or
  // the 'min-width' of its title.
  const freeWidth = 120;
  // A longer text stays cut, or the next columns go out of the window.
  const readable = 640;
  const readableOfAll = 400;
  let drag = null;
  let saveTimer = 0;

  const listTables = (name) => [...document.querySelectorAll('[data-table]')]
    .filter((table) => !name || table.dataset.table === name);
  const findMiddle = (table) => table.querySelector('.q-table__middle');
  const readSpace = (middle) => {
    const {paddingLeft, paddingRight} = getComputedStyle(middle);
    return middle.clientWidth - parseFloat(paddingLeft) - parseFloat(paddingRight);
  };
  const findStyle = (name) => {
    styleByTable[name] ??= document.head.appendChild(document.createElement('style'));
    return styleByTable[name];
  };
  const listTitles = (table) => [...table.querySelectorAll('thead th')]
    .filter((title) => title.offsetWidth);
  const sum = (numbers) => numbers.reduce((total, number) => total + number, 0);

  // The last column takes what is left. The first free one grows and shrinks with the window.
  const countWidths = (columns, look, space) => {
    const last = columns.length - 1;
    if (!look.widths) {
      const missing = columns.map((column) => (column.isFree ? column.least - column.width : 0));
      const total = space + sum(missing.filter((width) => width > 0));
      return {widths: null, total};
    }
    const widths = columns.map(({key, width, isFree, least}) => (
      look.widths[key] ?? (isFree ? Math.min(width, least) : width)
    ));
    const main = columns.findIndex((column) => column.isFree);
    if (main >= 0 && main < last && look.widths[columns[main].key]) {
      const total = sum(widths);
      const added = Math.max(space - Math.max(total, look.space), 0);
      const taken = space < look.space ? Math.max(total - space - look.overflow, 0) : 0;
      const left = Math.max(widths[main] - columns[main].least, 0);
      widths[main] += added - Math.min(taken, left);
    }
    return {widths, total: sum(widths)};
  };

  // A text that does not fit takes what the other columns have to spare. What is still missing comes
  // from the columns with a 'least', the last one first: a reason counts more than a long name.
  // A table that is wider than the window gets narrower first.
  const shareRoom = (columns, space = Infinity) => {
    const main = columns.findIndex((column) => column.isFree);
    const isNarrow = columns[main].width < columns[main].least;
    const wanted = columns.map(({width, need, most, least, isFree}) => (
      Math.max(Math.min(need, Math.max(most, width)), isFree ? least : 0)
    ));
    wanted[main] = Math.max(isNarrow ? 0 : columns[main].need, columns[main].least);
    const spares = columns.map(({width}, index) => Math.max(width - wanted[index], 0));
    const widths = columns.map(({width}) => width);
    const spare = sum(spares);
    let room = Math.max(spare - Math.max(sum(widths) - space, 0), 0);
    const order = [...columns.keys()].filter((index) => index !== main);
    for (const index of isNarrow ? [main, ...order] : [...order, main]) {
      const given = Math.min(Math.max(wanted[index] - widths[index], 0), room);
      widths[index] += given;
      room -= given;
      if (columns[index].least) continue;
      for (const giver of [...columns.keys()].reverse()) {
        const {least} = columns[giver];
        const missing = Math.max(wanted[index] - widths[index], 0);
        const left = least ? Math.max(widths[giver] - spares[giver] - least, 0) : 0;
        widths[giver] -= Math.min(missing, left);
        widths[index] += Math.min(missing, left);
      }
    }
    const taken = spare ? 1 - room / spare : 0;
    return widths.map((width, index) => Math.floor(width - spares[index] * taken));
  };

  const countShared = (columns, space) => {
    // Trap: the whole widths of five columns add up to a pixel more than the table has.
    const main = columns.findIndex((column) => column.isFree);
    const exact = columns.map((column, index) => ({
      ...column,
      width: column.isFree && index !== main
        ? Math.max(column.exactWidth, column.least)
        : column.exactWidth,
    }));
    const widths = shareRoom(exact, space)
      .map((width, index) => (columns[index].isFree ? Math.max(width, columns[index].least) : width));
    return {widths, total: sum(widths)};
  };

  const readNeed = (cell) => {
    const lines = [...cell.querySelectorAll('.first-line, .second-line')]
      .filter((line) => line.lastElementChild);
    if (!lines.length) {
      const text = cell.querySelector('.clamped');
      const isShort = !text || text.scrollHeight <= text.clientHeight + 1;
      return isShort ? 0 : Math.ceil(cell.offsetWidth * text.scrollHeight / text.clientHeight);
    }
    return cell.offsetWidth + Math.max(...lines.map((line) => {
      const hidden = [...line.querySelectorAll('.cut')]
        .map((text) => Math.max(text.scrollWidth - text.clientWidth, 0));
      const end = Math.max(...[...line.children].map((part) => part.getBoundingClientRect().right));
      return sum(hidden) + Math.ceil(end - line.getBoundingClientRect().right) + 1;
    }));
  };
  // The reason of a failure stands over several columns, each of them gives a part of its room.
  const readNeedAt = (row, place) => {
    let end = 0;
    for (const cell of [...row.cells].filter((other) => other.offsetWidth)) {
      end += cell.colSpan;
      if (place < end) return Math.ceil(readNeed(cell) / cell.colSpan);
    }
    return 0;
  };
  // A text that changes every second must not move the columns: they only grow while the rows
  // stay the same.
  const readNeeds = (table) => {
    const rows = [...table.querySelectorAll('tbody tr')];
    const mark = `${rows.length} ${findMiddle(table).clientWidth} ${titlesByTable.get(table)}`;
    const known = needsByTable.get(table);
    const needs = known?.mark === mark ? {...known.needs} : {};
    for (const [place, title] of listTitles(table).entries()) {
      if (!title.dataset.column || title.classList.contains('col-actions')) continue;
      const words = title.querySelector('.column-title');
      const {paddingLeft, paddingRight} = getComputedStyle(title);
      const head = words.scrollWidth + 20 + parseFloat(paddingLeft) + parseFloat(paddingRight);
      const need = Math.max(...rows.map((row) => readNeedAt(row, place)), 0);
      if (need) needs[title.dataset.column] = Math.max(needs[title.dataset.column] ?? 0, need, head);
    }
    return {mark, needs};
  };
  const isShared = (table) => Boolean(table.querySelector('thead th[data-most]'))
    && !lookByTable[table.dataset.table]?.widths;

  const readColumns = (table) => {
    const style = findStyle(table.dataset.table);
    const middle = findMiddle(table);
    const left = middle.scrollLeft;
    const needs = needsByTable.get(table)?.needs ?? {};
    style.disabled = true;
    const columns = listTitles(table).map((title) => ({
      key: title.dataset.column,
      width: title.offsetWidth,
      exactWidth: title.getBoundingClientRect().width,
      isFree: Boolean(title.dataset.column) && !title.style.width,
      least: parseFloat(getComputedStyle(title).minWidth) || (title.style.width ? 0 : freeWidth),
      most: Number(title.dataset.most) || 0,
      need: needs[title.dataset.column] ?? title.offsetWidth,
    }));
    style.disabled = false;
    return {columns, left};
  };

  // Where the text of each column begins, for the rows under a row. A hidden column begins halfway
  // to the next one, the buttons of a wide table stay at the edge of the window.
  const showPlaces = (table) => {
    const start = table.querySelector('.q-table').getBoundingClientRect().left;
    const middle = findMiddle(table);
    const edge = middle.getBoundingClientRect().left + parseFloat(getComputedStyle(middle).paddingLeft);
    const titles = [...table.querySelectorAll('thead th[data-column]')];
    const places = titles.map((title) => title.offsetWidth
      && title.getBoundingClientRect().left + parseFloat(getComputedStyle(title).paddingLeft)
      - (title.dataset.column === 'actions' ? edge : start));
    titles.forEach((title, index) => {
      const next = places.find((place, other) => place && other > index);
      places[index] ||= ((places[index - 1] ?? 0) + (next ?? 0)) / 2;
      table.style.setProperty(`--at-${title.dataset.column}`, `${Math.round(places[index])}px`);
    });
  };

  const show = (table, columns) => {
    const name = table.dataset.table;
    const look = lookByTable[name] ?? {};
    const space = readSpace(findMiddle(table));
    const {widths, total} = isShared(table)
      ? countShared(columns, space)
      : countWidths(columns, look, space);
    const scope = `[data-table="${CSS.escape(name)}"]`;
    const rules = total > space || widths ? [`${scope} .q-table { min-width: ${total}px; }`] : [];
    columns.forEach(({key}, index) => {
      if (!widths || !key) return;
      const width = index < columns.length - 1 ? `${widths[index]}px` : 'auto';
      rules.push(`${scope} th[data-column="${CSS.escape(key)}"] { width: ${width} !important; }`);
    });
    const text = rules.join('\n');
    const style = findStyle(name);
    if (style.textContent !== text) style.textContent = text;
    table.toggleAttribute('data-wide', total > space);
    showPlaces(table);
    return Math.max(total - space, 0);
  };

  const fit = (table) => {
    const middle = findMiddle(table);
    if (!middle?.clientWidth || drag?.table === table) return;
    spaceByTable.set(table, readSpace(middle));
    if (isShared(table)) needsByTable.set(table, readNeeds(table));
    const {columns, left} = readColumns(table);
    show(table, columns);
    middle.scrollLeft = left;
  };

  const save = (name) => {
    const {widths = {}, space = 0, overflow = 0} = lookByTable[name] ?? {};
    emitEvent('table_columns', {table: name, widths, space, overflow});
  };

  // The widths on the screen become the chosen ones: the other columns stay where they are.
  const keep = (table) => {
    const name = table.dataset.table;
    const widths = {...lookByTable[name]?.widths};
    for (const title of listTitles(table).slice(0, -1)) {
      const {column} = title.dataset;
      if (column) widths[column] = Math.floor(title.getBoundingClientRect().width);
    }
    lookByTable[name] = {widths, space: readSpace(findMiddle(table)), overflow: 0};
  };

  const resize = (table, columns, widthByColumn) => {
    const look = lookByTable[table.dataset.table];
    for (const [column, width] of Object.entries(widthByColumn)) {
      look.widths[column] = Math.round(Math.min(Math.max(width, narrowest), widest));
    }
    look.overflow = show(table, columns);
  };

  const measureField = (field) => {
    const pen = document.createElement('canvas').getContext('2d');
    pen.font = getComputedStyle(field).font;
    return pen.measureText(field.value).width + 20;
  };

  const measureText = (table, limit) => {
    const middle = findMiddle(table);
    const {scrollLeft, scrollTop} = middle;
    const style = findStyle(table.dataset.table);
    style.disabled = true;
    table.dataset.measured = '';
    const widthByColumn = {};
    const fields = [...table.querySelectorAll('tbody td input[data-cell]')];
    for (const title of listTitles(table)) {
      if (!title.querySelector('.column-edge')) continue;
      const typed = fields
        .filter((field) => field.closest('td').cellIndex === title.cellIndex)
        .map(measureField);
      const width = Math.max(Math.ceil(title.getBoundingClientRect().width) + 1, ...typed);
      widthByColumn[title.dataset.column] = Math.min(width, limit);
    }
    delete table.dataset.measured;
    style.disabled = false;
    middle.scrollTo(scrollLeft, scrollTop);
    return widthByColumn;
  };

  const fitText = (table, column) => {
    const {columns} = readColumns(table);
    const widthByColumn = measureText(table, column ? readable : readableOfAll);
    keep(table);
    resize(table, columns, column ? {[column]: widthByColumn[column]} : widthByColumn);
    save(table.dataset.table);
  };

  const findEdge = (event) => {
    const edge = event.target.closest?.('.column-edge');
    if (!edge) return null;
    const title = edge.closest('th');
    return {edge, title, column: title.dataset.column, table: edge.closest('[data-table]')};
  };

  const endDrag = (isSaved) => {
    if (!drag) return;
    const {table, look, isMoved} = drag;
    drag = null;
    document.documentElement.removeAttribute('data-resizing');
    if (!isMoved) return;
    if (!isSaved) {
      lookByTable[table.dataset.table] = look;
      fit(table);
      return;
    }
    save(table.dataset.table);
  };

  document.addEventListener('pointerdown', (event) => {
    const found = event.button === 0 && findEdge(event);
    if (!found) return;
    found.edge.setPointerCapture(event.pointerId);
    drag = {
      ...found,
      startX: event.clientX,
      width: found.title.getBoundingClientRect().width,
      look: lookByTable[found.table.dataset.table],
      isLast: listTitles(found.table).at(-1) === found.title,
      isMoved: false,
    };
  });
  document.addEventListener('pointermove', (event) => {
    if (!drag) return;
    const moved = event.clientX - drag.startX;
    if (!drag.isMoved) {
      if (Math.abs(moved) < 3) return;
      drag.isMoved = true;
      document.documentElement.setAttribute('data-resizing', '');
      drag.columns = readColumns(drag.table).columns;
      keep(drag.table);
    }
    resize(drag.table, drag.columns, {[drag.column]: drag.width + moved});
    if (drag.isLast) findMiddle(drag.table).scrollLeft = widest;
  });
  document.addEventListener('pointerup', () => endDrag(true));
  document.addEventListener('pointercancel', () => endDrag(false));
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !drag) return;
    event.stopPropagation();
    endDrag(false);
  }, true);
  document.addEventListener('dblclick', (event) => {
    const found = findEdge(event);
    if (found) fitText(found.table, found.column);
  });
  document.addEventListener('keydown', (event) => {
    const found = findEdge(event);
    if (!found || event.ctrlKey || event.metaKey || event.altKey) return;
    const step = {ArrowLeft: -1, ArrowRight: 1}[event.key];
    const isFit = event.key === 'Enter' || event.key === ' ';
    if (!step && !isFit) return;
    event.preventDefault();
    if (isFit) {
      fitText(found.table, found.column);
      return;
    }
    const {columns} = readColumns(found.table);
    const width = found.title.getBoundingClientRect().width;
    keep(found.table);
    resize(found.table, columns, {[found.column]: width + step * (event.shiftKey ? 64 : 16)});
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => save(found.table.dataset.table), 400);
  });
  document.addEventListener('focusin', (event) => {
    const found = findEdge(event);
    if (found) found.edge.setAttribute('aria-valuenow', found.title.offsetWidth);
  });

  const sizes = new ResizeObserver((changes) => {
    for (const {target} of changes) {
      const table = target.closest('[data-table]');
      if (table && spaceByTable.get(table) !== readSpace(target)) fit(table);
    }
  });
  const areNeedsNew = (table) => {
    if (!findMiddle(table).clientWidth) return false;
    const known = needsByTable.get(table);
    const {mark, needs} = readNeeds(table);
    return mark !== known?.mark
      || Object.keys(needs).some((column) => needs[column] > (known.needs[column] ?? 0));
  };
  const watch = (changes) => {
    const changed = new Set(changes.map(({target}) => target.closest('[data-table]')));
    for (const table of listTables()) {
      const middle = findMiddle(table);
      if (!middle) continue;
      const titles = [...table.querySelectorAll('thead th')]
        .map((title) => `${title.dataset.column}:${title.className}`)
        .join('|');
      if (titlesByTable.get(table) === titles) {
        if (changed.has(table) && isShared(table) && areNeedsNew(table)) fit(table);
        continue;
      }
      if (!titlesByTable.has(table)) sizes.observe(middle);
      titlesByTable.set(table, titles);
      fit(table);
    }
  };
  new MutationObserver(watch).observe(document.body, {
    childList: true, subtree: true, attributeFilter: ['class', 'data-column'],
  });

  const reset = (name) => {
    delete lookByTable[name];
    listTables(name).forEach(fit);
    save(name);
  };

  return {
    countWidths,
    shareRoom,
    readNeedAt,
    fitAll: (name) => listTables(name).forEach((table) => fitText(table)),
    reset,
    resetAll: () => Object.keys(lookByTable).forEach(reset),
  };
})();

// A tooltip of the browser comes for a text that is not cut too, and nobody can copy it.
(() => {
  const add = (parent, name, look) => {
    const element = parent.appendChild(document.createElement(name));
    element.className = look;
    return element;
  };
  const addButton = (text) => {
    const button = add(tools, 'button', 'text-button link');
    button.type = 'button';
    button.textContent = text;
    // The field or the dialog under the card keeps the focus.
    button.addEventListener('mousedown', (event) => event.preventDefault());
    return button;
  };
  const card = document.createElement('div');
  const words = add(card, 'div', 'full-text-words');
  const field = add(card, 'textarea', 'full-text-field');
  const tools = add(card, 'div', 'full-text-tools');
  const copy = addButton('[[Copy]]');
  const change = addButton('[[Edit]]');
  const keep = addButton('[[Save]]');
  card.className = 'full-text';
  field.setAttribute('aria-label', '[[Notes]]');
  let shown = null;
  let showTimer = 0;
  let hideTimer = 0;

  const isCut = (element) => element.scrollWidth > element.clientWidth + 1
    || (element.matches('.clamped') && element.scrollHeight > element.clientHeight + 1);
  const findCut = (target) => {
    const typed = target.closest('[data-table] input[data-cell]:not(.secret)');
    if (typed) return isCut(typed) ? typed : null;
    // '24 profiles' stands for their names, an open list shows them itself.
    const list = target.closest('.full-list');
    if (list) return list.dataset.full && !list.querySelector('.q-field--focused') ? list : null;
    let element = target.closest('.cut');
    while (element && !isCut(element)) element = element.parentElement.closest('.cut');
    return element;
  };
  const readText = (element, title) => {
    // Trap: a button has a 'value' too, and it is empty.
    const seen = element.matches('input') ? element.value : element.textContent;
    const text = element.dataset.full || seen.replace(/\s+/g, ' ').trim();
    return !title || text.includes(title) ? text : title.includes(text) ? title : `${text}\n${title}`;
  };

  const hide = () => {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    if (!shown) return;
    const {titled, title} = shown;
    if (titled && !titled.title) titled.title = title;
    shown = null;
    delete card.dataset.edited;
    card.remove();
  };
  const hideSoon = () => {
    if (!shown?.isEdited) hideTimer = setTimeout(hide, 250);
  };
  const show = () => {
    if (!shown?.element.isConnected) return;
    words.textContent = shown.text;
    copy.dataset.copy = shown.text;
    change.hidden = shown.note === undefined;
    document.body.append(card);
    const box = shown.element.getBoundingClientRect();
    const isLow = box.bottom + card.offsetHeight + 12 > innerHeight && box.top > innerHeight / 2;
    const left = Math.min(box.left - 9, innerWidth - card.offsetWidth - 8);
    card.style.left = `${Math.max(left, 8)}px`;
    card.style.top = `${isLow ? box.top - card.offsetHeight - 2 : box.bottom + 2}px`;
    words.scrollTop = 0;
  };
  const plan = (element) => {
    if (element === shown?.element) return;
    hide();
    if (!element) return;
    const titled = element.closest('[title]');
    const title = titled?.title;
    // Trap: the browser shows a 'title' above the card, and it says the same.
    titled?.removeAttribute('title');
    const {note} = element.dataset;
    shown = {element, titled, title, note, text: readText(element, title)};
    showTimer = setTimeout(show, 400);
  };

  const edit = (element) => {
    hide();
    const {note, full} = element.dataset;
    shown = {element, note, text: full, isEdited: true};
    field.value = full;
    card.dataset.edited = '';
    show();
    field.focus();
  };
  const endEdit = (isKept) => {
    const {note, text} = shown;
    const typed = field.value.trim();
    hide();
    if (isKept && typed !== text) emitEvent('profile_note', {profile_id: note, text: typed});
  };
  change.addEventListener('click', () => edit(shown.element));
  keep.addEventListener('click', () => endEdit(true));
  field.addEventListener('blur', () => {
    if (shown?.isEdited) endEdit(true);
  });
  field.addEventListener('keydown', (event) => {
    const isKept = event.key === 'Enter' && (event.metaKey || event.ctrlKey);
    if (!isKept && event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    const {element} = shown;
    endEdit(isKept);
    element.focus();
    hide();
  });
  document.addEventListener('click', (event) => {
    const element = event.target.closest('[data-note]');
    if (element) edit(element);
  });

  document.addEventListener('pointerover', (event) => {
    if (event.buttons || event.pointerType === 'touch' || shown?.isEdited) return;
    clearTimeout(hideTimer);
    if (card.contains(event.target)) return;
    const element = findCut(event.target);
    if (element || !card.isConnected) plan(element);
    else hideSoon();
  });
  document.addEventListener('focusin', (event) => {
    if (card.contains(event.target) || !event.target.matches?.('button:focus-visible')) return;
    plan(findCut(event.target.querySelector('.cut') ?? event.target));
  });
  document.addEventListener('focusout', (event) => {
    const isLeft = event.target.contains(shown?.element) && !event.target.matches(':hover');
    if (isLeft && !shown.isEdited) hide();
  });
  document.addEventListener('pointerdown', (event) => {
    if (!card.contains(event.target) && !shown?.isEdited) hide();
  }, true);
  document.addEventListener('scroll', (event) => {
    if (card.isConnected && !card.contains(event.target) && !shown.isEdited) hide();
  }, true);
  document.addEventListener('keydown', (event) => {
    if (shown?.isEdited) return;
    if (event.key === 'Escape' || event.target.matches?.('input, textarea')) hide();
  }, true);
  document.documentElement.addEventListener('pointerleave', hideSoon);
})();
