// Draws the page of a profile into '.screen canvas' and, in '.screen[data-mode=driven]', turns what the
// person does over it into steps for the hand of the profile: {kind: 'down', x: 312.5, y: 88, …}.
(() => {
  const pause = (duration) => new Promise((done) => setTimeout(done, duration));
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform);

  // The picture

  const leaveByCanvas = new Map();
  const sizeByBox = new WeakMap();
  const isSeen = (element) => {
    const box = element.getBoundingClientRect();
    return element.isConnected && box.width > 0 && box.bottom > 0 && box.top < innerHeight;
  };
  const isWatched = (canvas) => (
    document.visibilityState === 'visible' && Boolean(canvas.dataset.screen) && isSeen(canvas.parentElement)
  );
  // Where the picture stands inside of its box: a page narrower than a large box leaves room beside it, a small box is
  // full of the page from its left corner, so that all small ones are of one height.
  const findPicture = (box) => {
    const [width, height] = sizeByBox.get(box) ?? [1.6, 1];
    const isSmall = box.classList.contains('small-screen');
    const fit = isSmall ? Math.max : Math.min;
    const scale = fit(box.clientWidth / width, box.clientHeight / height);
    const left = isSmall ? 0 : (box.clientWidth - width * scale) / 2;
    const top = isSmall ? 0 : (box.clientHeight - height * scale) / 2;
    return {width, height, scale, left, top};
  };
  const put = (element, box, x, y) => {
    const picture = findPicture(box);
    element.style.left = `${picture.left + x * picture.scale}px`;
    element.style.top = `${picture.top + y * picture.scale}px`;
  };
  const replay = (element, name) => {
    element.getAnimations({subtree: true}).forEach((animation) => animation.cancel());
    element.classList.remove(name);
    void element.offsetWidth;
    element.classList.add(name);
  };
  const moveMouse = (box, left, top, presses) => {
    const mouse = box.querySelector('.screen-mouse');
    mouse.hidden = left === undefined;
    if (mouse.hidden) return;
    const [width, height] = sizeByBox.get(box);
    put(mouse, box, left * width, top * height);
    const isPress = mouse.dataset.presses !== undefined && mouse.dataset.presses !== presses;
    mouse.dataset.presses = presses;
    if (isPress) replay(mouse, 'pressed');
  };
  const showMark = (box, mark) => {
    const [, width, height, left, top, presses] = mark.split(' ');
    const [oldWidth, oldHeight] = sizeByBox.get(box) ?? [];
    if (oldWidth !== Number(width) || oldHeight !== Number(height)) {
      sizeByBox.set(box, [Number(width), Number(height)]);
      box.style.setProperty('--shape', Math.max(width / height, 1.6));
    }
    moveMouse(box, left, top, presses);
  };
  const draw = async (canvas, answer) => {
    const picture = await createImageBitmap(await answer.blob());
    if (canvas.width !== picture.width || canvas.height !== picture.height) {
      canvas.width = picture.width;
      canvas.height = picture.height;
    }
    canvas.getContext('2d').drawImage(picture, 0, 0);
    picture.close();
  };
  const watch = async (canvas) => {
    const leave = new AbortController();
    leaveByCanvas.set(canvas, leave);
    const box = canvas.parentElement;
    let shownAddress, seen;
    try {
      while (!leave.signal.aborted && canvas.dataset.screen) {
        const address = canvas.dataset.screen;
        if (address !== shownAddress) seen = '';
        shownAddress = address;
        // A connection to another computer can be lost without a word.
        const limit = setTimeout(() => leave.abort(), 15000);
        const question = `${address}?seen=${encodeURIComponent(seen)}`;
        const answer = await fetch(question, {cache: 'no-store', signal: leave.signal});
        if (answer.status === 200) await draw(canvas, answer);
        clearTimeout(limit);
        seen = answer.headers.get('x-screen') ?? '';
        box.toggleAttribute('data-live-now', Boolean(seen));
        if (seen) showMark(box, seen);
        else await pause(1000);
      }
    } catch (error) {
      console.debug('No screen', error);
      box.removeAttribute('data-live-now');
      if (!leave.signal.aborted) await pause(1000);
    } finally {
      box.removeAttribute('data-live-now');
      leaveByCanvas.delete(canvas);
    }
  };
  setInterval(() => {
    for (const [canvas, leave] of leaveByCanvas) if (!isWatched(canvas)) leave.abort();
    for (const canvas of document.querySelectorAll('canvas[data-screen]')) {
      if (isWatched(canvas) && !leaveByCanvas.has(canvas)) watch(canvas);
    }
  }, 500);

  // The steps

  const stepsByBox = new WeakMap();
  const flush = (box) => {
    const steps = stepsByBox.get(box) ?? [];
    stepsByBox.set(box, []);
    // Trap: socket.io keeps what is sent without a connection: the clicks of a minute would come at once.
    if (!steps.length || !window.socket?.connected) return;
    box.dispatchEvent(new CustomEvent('hand', {detail: steps}));
  };
  const send = (box, step, isUrgent = false) => {
    const steps = stepsByBox.get(box) ?? [];
    stepsByBox.set(box, steps);
    const last = steps.at(-1);
    if (last?.kind === 'drag' && step.kind === 'drag') Object.assign(last, step);
    else if (last?.kind === 'wheel' && step.kind === 'wheel') {
      last.dx += step.dx;
      last.dy += step.dy;
    } else steps.push(step);
    if (isUrgent) flush(box);
    else if (steps.length === 1) setTimeout(() => flush(box), 25);
  };
  const findBox = (event) => {
    const isOver = event.target.closest?.('.screen-over');
    return isOver ? null : event.target.closest?.('.screen[data-mode=driven] .screen-page');
  };
  const findPlace = (box, event) => {
    const frame = box.getBoundingClientRect();
    const picture = findPicture(box);
    const x = (event.clientX - frame.left - picture.left) / picture.scale;
    const y = (event.clientY - frame.top - picture.top) / picture.scale;
    const clamp = (value, size) => Math.min(Math.max(value, 0), size - 1);
    return {x: clamp(x, picture.width), y: clamp(y, picture.height)};
  };
  const listModifiers = (event) => [
    event.shiftKey && 'Shift',
    event.ctrlKey && 'Control',
    event.altKey && 'Alt',
    event.metaKey && 'Meta',
  ].filter(Boolean);
  const buttons = ['left', 'middle', 'right'];
  let pressedBox = null;
  let restTimer = 0;

  addEventListener('mousedown', (event) => {
    const box = findBox(event);
    if (!box || !buttons[event.button] || !sizeByBox.has(box)) return;
    event.preventDefault();
    clearTimeout(restTimer);
    box.querySelector('.screen-keys').focus({preventScroll: true});
    const place = findPlace(box, event);
    pressedBox = box;
    const ring = box.querySelector('.screen-ring');
    put(ring, box, place.x, place.y);
    replay(ring, 'shown');
    send(box, {
      kind: 'down',
      ...place,
      button: buttons[event.button],
      count: Math.max(event.detail, 1),
      modifiers: listModifiers(event),
      is_mac: isMac,
    }, true);
  }, true);
  addEventListener('mousemove', (event) => {
    if (pressedBox) {
      send(pressedBox, {kind: 'drag', ...findPlace(pressedBox, event)});
      return;
    }
    clearTimeout(restTimer);
    const box = findBox(event);
    if (!box || !sizeByBox.has(box)) return;
    const place = findPlace(box, event);
    restTimer = setTimeout(() => send(box, {kind: 'rest', ...place}), 250);
  }, {capture: true, passive: true});
  addEventListener('mouseup', (event) => {
    if (!pressedBox) return;
    send(pressedBox, {kind: 'up', ...findPlace(pressedBox, event)}, true);
    pressedBox = null;
  }, true);
  addEventListener('blur', () => {
    clearTimeout(restTimer);
    if (pressedBox) send(pressedBox, {kind: 'up'}, true);
    pressedBox = null;
  });
  addEventListener('contextmenu', (event) => { if (findBox(event)) event.preventDefault(); }, true);
  addEventListener('wheel', (event) => {
    const box = findBox(event);
    if (!box || !sizeByBox.has(box)) return;
    event.preventDefault();
    // Firefox counts in lines.
    const unit = event.deltaMode === 1 ? 33 : 1;
    send(box, {kind: 'wheel', ...findPlace(box, event), dx: event.deltaX * unit, dy: event.deltaY * unit});
  }, {capture: true, passive: false});

  // The keys

  const pressedKeys = new Set([
    'Enter', 'Tab', 'Backspace', 'Delete', 'Escape', 'Home', 'End', 'PageUp', 'PageDown',
    'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
  ]);
  const editLetters = new Set(['a', 'b', 'c', 'i', 'k', 'u', 'x', 'y', 'z']);
  const copy = () => {
    const answer = new Promise((done, refuse) => {
      window.screenCopied = done;
      setTimeout(refuse, 5000);
    });
    if (!window.isSecureContext || !navigator.clipboard?.write) {
      // An app on another computer has no clipboard for its page, 'copy' of a field still works there.
      answer.then((text) => {
        const field = document.activeElement;
        field.value = text;
        field.select();
        document.execCommand('copy');
        field.value = '';
      }, () => {});
      return;
    }
    const text = answer.then((copied) => new Blob([copied], {type: 'text/plain'}));
    navigator.clipboard.write([new ClipboardItem({'text/plain': text})]).catch(() => {});
  };
  const findKeys = (event) => event.target.closest?.('.screen[data-mode=driven] .screen-keys');
  const sendText = (field) => {
    const text = field.value;
    field.value = '';
    if (text) send(field.closest('.screen-page'), {kind: 'text', text});
  };
  addEventListener('keydown', (event) => {
    const field = findKeys(event);
    if (!field) return;
    event.stopPropagation();
    if (event.isComposing || event.keyCode === 229) return;
    const box = field.closest('.screen-page');
    const screen = field.closest('.screen');
    const isChord = (event.ctrlKey || event.metaKey) && !event.getModifierState('AltGraph');
    // The letter of the place: 'Ctrl+С' of a Russian keyboard is 'KeyC'.
    const letter = /^Key([A-Z])$/.exec(event.code)?.[1].toLowerCase();
    if (isChord && letter === 'r') {
      event.preventDefault();
      screen.querySelector('.screen-reload').click();
      return;
    }
    if (isChord && letter === 'l') {
      event.preventDefault();
      screen.querySelector('.screen-field input').select();
      return;
    }
    const isEdit = isChord && editLetters.has(letter);
    if (!isEdit && !pressedKeys.has(event.key)) return;
    event.preventDefault();
    sendText(field);
    if (isEdit && (letter === 'c' || letter === 'x')) copy();
    send(box, {
      kind: 'key',
      key: isEdit ? letter : event.key,
      modifiers: listModifiers(event),
      is_mac: isMac,
    }, true);
  }, true);
  for (const name of ['keyup', 'keypress']) {
    addEventListener(name, (event) => { if (findKeys(event)) event.stopPropagation(); }, true);
  }
  addEventListener('input', (event) => {
    const field = event.target.closest?.('.screen-keys');
    if (!field) return;
    event.stopPropagation();
    // The page is not the person's any more: these letters would come with their next ones.
    if (!findKeys(event)) field.value = '';
    else if (!event.isComposing) sendText(field);
  }, true);
  addEventListener('compositionend', (event) => {
    const field = findKeys(event);
    if (field) sendText(field);
  }, true);
  addEventListener('paste', (event) => {
    const field = findKeys(event);
    if (!field) return;
    event.preventDefault();
    const text = event.clipboardData.getData('text/plain').slice(0, 200000);
    if (text) send(field.closest('.screen-page'), {kind: 'paste', text}, true);
  }, true);

  // The window around

  // A window that is silent for some seconds has left the page.
  setInterval(() => {
    for (const box of document.querySelectorAll('.screen[data-mode=driven] .screen-page')) {
      if (isSeen(box)) send(box, {kind: 'alive'}, true);
    }
  }, 1000);
  addEventListener('click', (event) => {
    const box = event.target.closest?.('.screen[data-mode=live] .screen-page');
    if (box) replay(box.querySelector('.screen-hint'), 'shown');
  });
  // The first click into the address picks all of it, as in a browser.
  let freshAddress = null;
  addEventListener('focusin', (event) => {
    freshAddress = event.target.closest?.('.screen-field input') ?? null;
  });
  addEventListener('click', (event) => {
    const isPicked = event.target.selectionStart !== event.target.selectionEnd;
    if (event.target === freshAddress && !isPicked) freshAddress.select();
    freshAddress = null;
  });
  addEventListener('keydown', (event) => {
    const field = event.target.closest?.('.screen-field input');
    const large = document.querySelector('.screen.large:not([data-mode=driven])');
    if (event.key !== 'Escape' || !(field || large)) return;
    // A dialog around the screen would close with the same key.
    event.stopPropagation();
    if (field) field.blur();
    else large.querySelector('.screen-size').click();
  }, true);
})();
