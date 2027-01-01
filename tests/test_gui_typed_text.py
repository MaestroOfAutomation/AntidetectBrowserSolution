"""Набранное в диалоге не пропадает от щелчка мимо и от Esc."""
import json

import pytest

from antidetect.gui.constants import KEEP_TYPED_SCRIPT
from tests.test_driver import run_node


@pytest.mark.parametrize('action', ['mousedown', 'keyup'])
@pytest.mark.parametrize(('options', 'is_kept'), [
    ({}, True),
    ({'value': '  '}, False),
    ({'isTyped': False}, False),
    ({'isSearch': True}, False),
    ({'savesItself': True}, False),
    ({'hasMenu': True}, False),
])
def test_typed_text_keeps_dialog(action: str, options: dict[str, str | bool], is_kept: bool):
    """
    Держит только то, что набрал человек: пустое, вписанное программой и поиск терять не жалко, правка прокси сохраняет
    себя сама, а открытый список закрывается первым.
    """
    script = KEEP_TYPED_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const options = {{value: '203.0.113.7:1080', isTyped: true, ...{json.dumps(options)}}};
        const handlers = {{}};
        const listen = (name, handler) => {{ handlers[name] = handler; }};
        const field = {{value: options.value, closest: (selector) => {{
          if (selector !== '.search, .palette') throw Error(selector);
          return options.isSearch ? {{}} : null;
        }}}};
        const card = {{querySelectorAll: () => [field], animate() {{}}}};
        const dialog = {{querySelector: (selector) => {{
          if (selector !== '.dialog:not(.saves-itself)') throw Error(selector);
          return options.savesItself ? null : card;
        }}}};
        const document = {{
          addEventListener: listen, querySelectorAll: () => [dialog], querySelector: () => options.hasMenu ? {{}} : null,
        }};
        const window = {{addEventListener: listen}};
        const matchMedia = () => ({{matches: false}});
        {script}
        if (options.isTyped) handlers.input({{target: field}});
        let isStopped = false;
        handlers[{json.dumps(action)}]({{
          key: 'Escape', target: {{matches: () => true, closest: () => dialog}},
          preventDefault() {{}}, stopImmediatePropagation() {{ isStopped = true; }},
        }});
        console.log(JSON.stringify(isStopped));
    """) is is_kept
