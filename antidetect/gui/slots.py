# With 'virtual-scroll' the $parent of a body slot is QVirtualScroll: row events miss the table.
TABLE_PROPS = (
    'flat hide-selected-banner binary-state-sort :rows-per-page-options="[100]" '
    ':table-row-class-fn="(row) => row.row_class"'
)
TABLE_PAGE_SIZE = 100
# A click with Shift goes on from the last checked row over every page in the order of the table.
# Trap: Chrome selects the text between two clicks with Shift.
PICK_ROWS_HANDLERS = """:model-value="props.selected"
              @mousedown="(event) => { if (event.shiftKey) event.preventDefault(); }"
              @update:model-value="(added, event) => {
                const key = $parent.rowKey;
                const keys = $parent.filteredSortedRows.map((row) => row[key]);
                const last = keys.indexOf($parent.$el.dataset.lastPicked);
                const index = keys.indexOf(props.key);
                const isRange = event.shiftKey && last >= 0
                  && (!added || $parent.isRowSelected(keys[last]));
                const start = isRange ? Math.min(last, index) : index;
                const end = isRange ? Math.max(last, index) : index;
                const picked = keys
                  .slice(start, end + 1)
                  .filter((rowKey) => $parent.isRowSelected(rowKey) !== added);
                $parent.$el.dataset.lastPicked = props.key;
                $parent.$emit('selection', {
                  added, keys: picked, rows: picked.map((rowKey) => ({[key]: rowKey})),
                });
              }"
"""
# Quasar calls every one of them 'Select row'.
ROW_COLOR_TEMPLATE = """<span class="row-color" :style="{background: props.row.color}"></span>"""
SELECTION_SLOT = f"""
  {ROW_COLOR_TEMPLATE}
  <q-checkbox {PICK_ROWS_HANDLERS}
              :aria-label="'[[Select {{name}}]]'
                .replace('{{name}}', () => props.row.name || props.row.address)"></q-checkbox>
"""

# Trap: QTh sorts by a click, Enter and Space on everything inside it, hence the '.stop'.
COLUMN_EDGE_TEMPLATE = """
  <span class="column-edge" role="separator" aria-orientation="vertical" tabindex="0"
        :aria-label="'[[Width of {name}]]'.replace('{name}', () => COLUMN.label)"
        title="[[Drag to change the width, double-click to fit the text, right-click for more.]]"
        @mousedown.prevent @click.stop @keyup.stop></span>
"""
HEADER_CELL_SLOT = f"""
<q-th :props="props" :data-column="props.col.width_name || props.col.name"
      :data-most="props.col.most">
  <span class="column-title cut">{{{{ props.col.label }}}}</span>
  <template v-if="props.col.label">{COLUMN_EDGE_TEMPLATE.replace('COLUMN', 'props.col')}</template>
</q-th>
"""

# '100cqw' is the width of the table, 774px are the least widths of the columns.
PROFILE_ROOM = '(100cqw - 774px - var(--start-width))'
PROFILE_COLUMNS: list[dict] = [
    {
        'name': 'name',
        'label': 'Profile',
        'field': 'name_sort',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: 180px',
    },
    {
        'name': 'tags',
        'label': 'Tags',
        'field': 'all_tags',
        'align': 'left',
        'sortable': True,
        'classes': 'col-tags',
        'headerClasses': 'col-tags',
        'headerStyle': 'width: 148px',
    },
    {
        'name': 'location',
        'most': 320,
        'label': 'Location',
        'field': 'location_sort',
        'align': 'left',
        'sortable': True,
        'classes': 'col-location',
        'headerClasses': 'col-location',
        'headerStyle': f'width: calc(176px + max(0px, {PROFILE_ROOM} * 0.2))',
    },
    {
        'name': 'notes',
        'label': 'Notes',
        'field': 'notes',
        'align': 'left',
        'classes': 'col-notes',
        'headerClasses': 'col-notes',
        'headerStyle': 'width: 220px',
    },
    {
        'name': 'device',
        'most': 220,
        'label': 'Device',
        'field': 'device_sort',
        'align': 'left',
        'sortable': True,
        'classes': 'col-device',
        'headerClasses': 'col-device',
        'headerStyle': f'width: calc(150px + max(0px, {PROFILE_ROOM} * 0.04)); min-width: 150px',
    },
    {
        'name': 'last_started',
        'most': 260,
        'label': 'Last start',
        'field': 'last_started_sort',
        'align': 'left',
        'sortable': True,
        'sortOrder': 'da',
        'headerStyle': f'width: calc(164px + max(0px, {PROFILE_ROOM} * 0.2))',
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'profile_id',
        'align': 'right',
        'classes': 'col-actions',
        'headerClasses': 'col-actions',
        'headerStyle': 'width: calc(var(--start-width) + 44px)',
    },
]
RARE_PROFILE_COLUMNS: frozenset[str] = frozenset({'tags', 'notes'})

PROXY_COLUMNS: list[dict] = [
    {
        'name': 'location',
        'label': 'Location',
        'field': 'location_sort',
        'align': 'left',
        'sortable': True,
        'classes': 'col-main',
        'headerStyle': 'min-width: 200px',
    },
    {
        'name': 'address',
        'most': 320,
        'label': 'Address',
        'field': 'host',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: clamp(190px, 19cqw, 280px)',
    },
    {
        'name': 'tags',
        'most': 200,
        'label': 'Label and tags',
        'field': 'label',
        'align': 'left',
        'sortable': True,
        'classes': 'col-label',
        'headerClasses': 'col-label',
        'headerStyle': 'width: clamp(128px, 13cqw, 200px); min-width: 96px',
    },
    {
        'name': 'last_check',
        'most': 160,
        'label': 'Last check',
        'field': 'last_check_sort',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: 126px',
    },
    {
        'name': 'used_by',
        'most': 200,
        'label': 'Used by',
        'field': 'used_by_count',
        'align': 'left',
        'sortable': True,
        'classes': 'col-used',
        'headerClasses': 'col-used',
        'headerStyle': 'width: 124px; min-width: 96px',
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'proxy_id',
        'align': 'right',
        'classes': 'col-actions',
        'headerClasses': 'col-actions',
        'headerStyle': 'width: calc(var(--start-width) + 28px)',
    },
]

RESULT_COLUMNS: list[dict] = [
    {
        'name': 'outcome',
        'most': 160,
        'label': 'Outcome',
        'field': 'outcome',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: var(--outcome-width)',
    },
    {
        'name': 'profile',
        'most': 180,
        'label': 'Profile',
        'field': 'profile_sort',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: clamp(132px, 15cqw, 180px)',
    },
    {
        'name': 'task',
        'most': 200,
        'label': 'Task',
        'field': 'task',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: 18cqw',
    },
    {
        'name': 'found',
        'most': 640,
        'label': 'Found',
        'field': 'found',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: var(--any-found-width)',
    },
    {
        'name': 'remark',
        'most': 420,
        'label': 'Remark',
        'field': 'remark',
        'align': 'left',
        'headerStyle': 'min-width: 88px',
    },
    {
        'name': 'used',
        'most': 320,
        'label': 'Values',
        'field': 'used',
        'align': 'left',
        'headerStyle': 'width: 160px',
    },
    {
        'name': 'cost',
        'label': 'Cost',
        'field': 'cost',
        'align': 'right',
        'sortable': True,
        'headerStyle': 'width: 76px',
    },
    {
        'name': 'duration',
        'label': 'Time',
        'field': 'duration',
        'align': 'right',
        'sortable': True,
        'headerStyle': 'width: 64px',
    },
    {
        'name': 'started',
        'most': 200,
        'label': 'Started',
        'field': 'started',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: var(--started-width)',
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'actions',
        'align': 'right',
        'headerStyle': 'width: 40px',
        'classes': 'col-actions',
        'headerClasses': 'col-actions',
    },
]

TASK_COLUMNS: list[dict] = [
    {
        'name': 'picture',
        'label': '',
        'field': 'picture',
        'headerStyle': 'width: var(--picture-width)',
        'classes': 'col-picture',
        'headerClasses': 'col-picture',
    },
    {
        'name': 'task',
        'label': 'Task',
        'field': 'title',
        'align': 'left',
        'headerStyle': 'min-width: 180px',
    },
    {
        'name': 'now',
        'most': 420,
        'label': 'Now and last time',
        'field': 'now',
        'align': 'left',
        'headerStyle': 'width: var(--now-width)',
    },
    {
        'name': 'next',
        'most': 200,
        'label': 'column|Next start',
        'field': 'next',
        'align': 'left',
        'headerStyle': 'width: var(--next-width)',
    },
    {
        'name': 'cost',
        'most': 160,
        'label': 'Cost',
        'field': 'cost',
        'align': 'left',
        'headerStyle': 'width: var(--cost-width)',
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'actions',
        'align': 'right',
        'headerStyle': 'width: var(--task-actions-width)',
        'classes': 'col-actions',
        'headerClasses': 'col-actions',
    },
]

VALUE_COLUMN_BY_KIND: dict[str, dict[str, object]] = {
    'given': {
        'most': 260,
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: var(--given-width)',
    },
    'found': {
        'most': 420,
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: var(--found-width)',
    },
}
RUN_COLUMNS: list[dict] = [
    {
        'name': 'color',
        'label': '',
        'field': 'color',
        'headerStyle': 'width: 28px',
    },
    {
        'name': 'profile',
        'most': 220,
        'label': 'Profile',
        'field': 'profile_sort',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: clamp(132px, 16cqw, 220px)',
    },
    {
        'name': 'outcome',
        'most': 160,
        'label': 'Outcome',
        'field': 'rank',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'width: var(--outcome-width)',
    },
    {
        'name': 'words',
        'most': 640,
        'label': 'What happened',
        'field': 'words',
        'align': 'left',
    },
    {
        'name': 'time',
        'label': 'Time',
        'field': 'duration',
        'align': 'right',
        'sortable': True,
        'headerStyle': 'width: 64px',
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'actions',
        'align': 'right',
        'headerStyle': 'width: var(--run-actions-width)',
        'classes': 'col-actions',
        'headerClasses': 'col-actions',
    },
]

VALUE_PROFILE_COLUMN: dict = {
    'name': 'profile',
    'label': 'Profile',
    'field': 'title',
    'align': 'left',
    'headerStyle': 'width: 148px',
}

# 'da' sorts the highest numbers first with the first click.
OFFER_COUNT_COLUMN: dict = {
    'name': 'count',
    'label': 'In stock',
    'field': 'count',
    'align': 'right',
    'sortable': True,
    'sortOrder': 'da',
    'headerStyle': 'width: 80px',
}
OFFER_RATE_COLUMN: dict = {
    'name': 'rate',
    'label': 'Delivered',
    'field': 'rate',
    'align': 'right',
    'sortable': True,
    'sortOrder': 'da',
    'headerStyle': 'width: 92px',
}
SERVICE_COLUMNS: list[dict] = [
    {
        'name': 'title',
        'label': 'Service',
        'field': 'title',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: 100px',
    },
    {
        'name': 'price',
        'label': 'From',
        'field': 'price',
        'align': 'right',
        'sortable': True,
        'headerStyle': 'width: 76px',
    },
]
COUNTRY_COLUMNS: list[dict] = [
    {
        'name': 'title',
        'label': 'Country',
        'field': 'title',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: 100px',
    },
    OFFER_RATE_COLUMN,
    OFFER_COUNT_COLUMN,
    {
        'name': 'price',
        'label': 'From',
        'field': 'price',
        'align': 'right',
        'sortable': True,
        'headerStyle': 'width: 76px',
    },
]
OPERATOR_COLUMNS: list[dict] = [
    {
        'name': 'title',
        'label': 'Operator',
        'field': 'title',
        'align': 'left',
        'sortable': True,
        'headerStyle': 'min-width: 100px',
    },
    OFFER_RATE_COLUMN,
    OFFER_COUNT_COLUMN,
    {
        'name': 'price',
        'label': 'Price',
        'field': 'price',
        'align': 'right',
        'sortable': True,
        'headerStyle': 'width: 90px',
    },
    {
        'name': 'affordable',
        'label': 'Enough for',
        'field': 'affordable',
        'align': 'right',
        'sortable': True,
        'sortOrder': 'da',
        'classes': 'col-affordable',
        'headerClasses': 'col-affordable',
        'headerStyle': 'width: 98px',
    },
]

HISTORY_COLUMNS: list[dict] = [
    {
        'name': 'time',
        'label': 'clock|Time',
        'field': 'time',
        'align': 'left',
        'headerStyle': 'width: 64px',
    },
    {
        'name': 'length',
        'label': 'Open for',
        'field': 'length',
        'align': 'left',
        'headerStyle': 'width: clamp(68px, 10vw, 96px)',
    },
    {
        'name': 'exit',
        'label': 'Location',
        'field': 'place',
        'align': 'left',
        'headerStyle': 'width: clamp(104px, 20vw, 200px)',
    },
    {
        'name': 'ip',
        'label': 'Exit IP',
        'field': 'ip',
        'align': 'left',
        'headerStyle': 'width: clamp(104px, 12vw, 120px)',
    },
    {
        'name': 'device',
        'label': 'Device',
        'field': 'device',
        'align': 'left',
    },
    {
        'name': 'browser',
        'label': 'Browser',
        'field': 'browser',
        'align': 'left',
        'headerStyle': 'width: clamp(120px, 20vw, 190px)',
    },
]

TAGS_TEMPLATE = """
    <span v-for="tag in props.row.shown_tags" :key="tag" class="tag cut">{{ tag }}</span>
    <span v-if="props.row.more_tags" :title="props.row.all_tags">+{{ props.row.more_tags }}</span>
"""

PLACE_LINKS_TEMPLATE = """
      <span v-if="props.row.is_proxy_checked">[[Checking…]]</span>
      <template v-else>
        <button v-if="props.row.repair_event" type="button" class="text-button link"
                @click="() => $parent.$emit(props.row.repair_event, props.row)">
          {{ props.row.repair_title }}</button>
        <button v-else-if="props.row.is_repair_offered" type="button" class="text-button link"
                @click="() => $parent.$emit('proxy', props.row)">[[Choose a proxy…]]</button>
        <button v-if="props.row.is_check_offered" type="button" class="text-button link cut"
                @click="() => $parent.$emit('check_proxy', props.row)">[[Check again]]</button>
        <button v-if="props.row.is_restart_offered" type="button" class="text-button link"
                @click="() => $parent.$emit('restart', props.row)">[[Restart]]</button>
        <button v-if="props.row.is_renew_offered" type="button" class="text-button link"
                @click="() => $parent.$emit('renew_ip', props.row)">[[New IP]]</button>
        <button v-if="props.row.tunnel_title" type="button" class="text-button link"
                @click="() => $parent.$emit('download_tunnel', props.row)">
          {{ props.row.tunnel_title }}</button>
      </template>
"""

ROW_TAGS_TEMPLATE = """
      <button v-for="tag in props.row.shown_tags" :key="tag" type="button"
              class="text-button tag cut"
              @click="() => $parent.$emit('tag', tag)">{{ tag }}</button>
      <span v-if="props.row.more_tags" :title="props.row.all_tags">+{{ props.row.more_tags }}</span>
"""

PROFILE_NAME_SLOT = f"""
<q-td :props="props">
  <div class="two-lines">
    <div class="first-line">
      <button type="button" class="text-button name cut" :data-profile="props.row.profile_id"
              @click="() => $parent.$emit('edit', props.row)">{{{{ props.row.name }}}}</button>
      <q-btn v-if="props.row.has_code" flat icon="sym_o_key" class="btn-icon line-tool"
             title="[[Copy the 2FA code]]" :data-code-of="props.row.profile_id"
             :aria-label="'[[Copy the 2FA code of {{name}}]]'
               .replace('{{name}}', () => props.row.name)">
      </q-btn>
    </div>
    <div v-if="props.row.vanish_text || props.row.match || props.row.all_tags || props.row.notes"
         class="second-line">
      <template v-if="props.row.vanish_text">
        <span class="cut">{{{{ props.row.vanish_text }}}}</span>
        <button type="button" class="text-button link"
                title="[[Keep this profile with its cookies and logins]]"
                @click="() => $parent.$emit('keep', props.row)">[[Keep]]</button>
      </template>
      <span v-if="props.row.match" class="cut match" :class="props.row.match_class"
            :title="props.row.match_title">{{{{ props.row.match }}}}</span>
      <span class="row-tags">{ROW_TAGS_TEMPLATE}</span>
      <button v-if="props.row.notes && !props.row.match" type="button"
              class="text-button cut row-note" :data-note="props.row.profile_id"
              :data-full="props.row.notes">{{{{ props.row.notes }}}}</button>
    </div>
  </div>
</q-td>
"""

TAGS_SLOT = f"""
<q-td :props="props">
  <div class="cell">{ROW_TAGS_TEMPLATE}</div>
</q-td>
"""

PROFILE_LOCATION_SLOT = f"""
<q-td :props="props">
  <div class="two-lines">
    <div class="first-line">
      <button type="button" class="text-button cut" :class="props.row.place_text_class"
              :title="props.row.place_title"
              @click="() => $parent.$emit('proxy', props.row)">
        {{{{ props.row.place_text }}}}</button>
      <q-btn v-if="props.row.can_renew_ip" flat icon="sym_o_autorenew" class="btn-icon line-tool"
             title="[[New IP]]"
             :disable="props.row.is_ip_busy"
             :aria-label="'[[New IP for {{name}}]]'.replace('{{name}}', () => props.row.name)"
             @click="() => $parent.$emit('renew_ip', props.row)"></q-btn>
    </div>
    <div class="second-line">{PLACE_LINKS_TEMPLATE}
      <span class="cut place-note">{{{{ props.row.place_note }}}}</span>
    </div>
  </div>
</q-td>
"""

NOTES_SLOT = """
<q-td :props="props">
  <div class="cell">
    <button type="button" class="text-button cut note" :data-note="props.row.profile_id"
            :data-full="props.row.notes">{{ props.row.notes || '[[Add a note]]' }}</button>
  </div>
</q-td>
"""

DEVICE_SLOT = """
<q-td :props="props">
  <div class="two-lines">
    <div class="first-line">
      <span class="cut" :data-full="props.row.device_title">{{ props.row.device_text }}</span>
    </div>
    <div class="second-line">
      <span class="cut" :class="props.row.device_note_class"
            :title="props.row.device_title">{{ props.row.device_note }}</span>
    </div>
  </div>
</q-td>
"""

LAST_STARTED_SLOT = """
<q-td :props="props">
  <div class="two-lines">
    <div class="first-line">
      <span class="state-line" :class="props.row.state_look">
        <q-spinner v-if="props.row.state_look === 'wait'" size="10px"></q-spinner>
        <span v-else-if="props.row.state_look" class="dot"></span>
        <span class="cut">{{ props.row.state_text }}</span>
      </span>
    </div>
    <div v-if="props.row.state_note" class="second-line">
      <button v-if="props.row.state_event" type="button" class="text-button cut"
              :class="props.row.state_note_look" :title="props.row.state_title"
              @click="() => $parent.$emit(props.row.state_event, props.row)">
        {{ props.row.state_note }}</button>
      <span v-else class="cut" :class="props.row.state_note_look">{{ props.row.state_note }}</span>
    </div>
  </div>
</q-td>
"""

PROFILE_ACTIONS_SLOT = """
<q-td :props="props">
  <div class="row-actions">
    <q-btn v-if="props.row.action === 'cancel'" flat no-caps icon="sym_o_close"
           label="[[Cancel]]" class="btn-row"
           :aria-label="'[[Cancel {name}]]'.replace('{name}', () => props.row.name)"
           @click="() => $parent.$emit('stop', props.row)"></q-btn>
    <q-btn v-else-if="props.row.action === 'stopping'" flat no-caps disable icon="sym_o_stop"
           label="[[Stopping]]" class="btn-row btn-stopping"
           :aria-label="'[[{name} is stopping]]'
             .replace('{name}', () => props.row.name)"></q-btn>
    <q-btn v-else-if="props.row.action === 'answer'" flat no-caps icon="sym_o_reply"
           label="[[Answer]]" class="btn-row asks"
           :aria-label="'[[Answer in {name}]]'.replace('{name}', () => props.row.name)"
           @click="() => $parent.$emit('open_run', props.row)"></q-btn>
    <q-btn v-else-if="props.row.action === 'give_back'" flat no-caps icon="sym_o_undo"
           label="[[Give back]]" class="btn-row asks"
           :aria-label="'[[Give {name} back to the AI]]'.replace('{name}', () => props.row.name)"
           @click="() => $parent.$emit('give_back', props.row)"></q-btn>
    <q-btn v-else-if="props.row.action === 'watch'" flat no-caps icon="sym_o_visibility"
           label="[[Watch]]" class="btn-row"
           :aria-label="'[[Watch the AI in {name}]]'.replace('{name}', () => props.row.name)"
           @click="() => $parent.$emit('open_run', props.row)"></q-btn>
    <q-btn v-else-if="props.row.action === 'stop'" flat no-caps icon="sym_o_stop"
           label="[[Stop]]" class="btn-row"
           :aria-label="'[[Stop {name}]]'.replace('{name}', () => props.row.name)"
           @click="() => $parent.$emit('stop', props.row)"></q-btn>
    <q-btn v-else flat no-caps icon="sym_o_play_arrow" label="[[Start]]"
           class="btn-row start-button"
           :aria-label="'[[Start {name}]]'.replace('{name}', () => props.row.name)"
           @click="() => $parent.$emit('start', props.row)"></q-btn>
    <q-btn flat icon="sym_o_more_vert" class="btn-icon row-menu"
           :aria-label="'[[More actions for {name}]]'.replace('{name}', () => props.row.name)">
      <q-menu auto-close anchor="center left" self="center right" max-height="95vh">
        <q-list style="min-width: 200px">
          <q-item v-if="props.row.status === 'running' && props.row.action !== 'stop'" clickable
                  @click="() => $parent.$emit('stop', props.row)">
            <q-item-section>[[Stop]]</q-item-section>
          </q-item>
          <q-item v-if="props.row.is_restart_needed || props.row.is_restart_offered" clickable
                  @click="() => $parent.$emit('restart', props.row)">
            <q-item-section>[[Restart]]</q-item-section>
          </q-item>
          <q-item clickable @click="() => $parent.$emit('edit', props.row)">
            <q-item-section>[[Edit]]</q-item-section>
          </q-item>
          <q-item clickable @click="() => $parent.$emit('proxy', props.row)">
            <q-item-section>[[Change proxy…]]</q-item-section>
          </q-item>
          <q-item v-if="props.row.proxy_url" clickable
                  @click="() => $parent.$emit('renew_ip', props.row)">
            <q-item-section>[[New IP]]</q-item-section>
          </q-item>
          <q-item clickable @click="() => $parent.$emit('warm_up', props.row)">
            <q-item-section>[[Warm up…]]</q-item-section>
            <q-item-section v-if="props.row.warm_up_at" side class="hint">
              {{ props.row.warm_up_at }}</q-item-section>
          </q-item>
          <q-item clickable @click="() => $parent.$emit('cookies', props.row)">
            <q-item-section>[[Cookies…]]</q-item-section>
          </q-item>
          <q-item clickable @click="() => $parent.$emit('logins', props.row)">
            <q-item-section>[[Logins…]]</q-item-section>
          </q-item>
          <q-item v-if="props.row.has_code" clickable :data-code-of="props.row.profile_id">
            <q-item-section>[[Copy the 2FA code]]</q-item-section>
          </q-item>
          <q-item clickable @click="() => $parent.$emit('check', props.row)">
            <q-item-section>[[Check profile…]]</q-item-section>
          </q-item>
          <q-separator></q-separator>
          <q-item clickable class="submenu-item" aria-haspopup="menu" @click.stop>
            <q-item-section>[[Copy]]</q-item-section>
            <q-item-section side><q-icon name="sym_o_chevron_right"></q-icon></q-item-section>
            <q-menu auto-close anchor="top left" self="top right" class="submenu" max-height="95vh">
              <q-list style="min-width: 200px">
                <q-item clickable @click="() => $parent.$emit('clone', props.row)">
                  <q-item-section>[[Clone]]</q-item-section>
                </q-item>
                <q-item clickable @click="() => $parent.$emit('template', props.row)">
                  <q-item-section>[[Save as a template…]]</q-item-section>
                </q-item>
                <q-item clickable @click="() => $parent.$emit('export', props.row)">
                  <q-item-section>[[Export with logins…]]</q-item-section>
                </q-item>
                <q-item v-if="props.row.proxy_url" clickable :data-copy="props.row.proxy_url"
                        :data-copy-note="props.row.copy_note">
                  <q-item-section>[[Copy proxy]]</q-item-section>
                </q-item>
                <q-item v-if="props.row.cdp_path" clickable :data-copy="props.row.cdp_path"
                        data-copy-origin="ws" data-copy-note="[[Copied the CDP address]]">
                  <q-item-section>[[Copy CDP address]]</q-item-section>
                </q-item>
              </q-list>
            </q-menu>
          </q-item>
          <q-item clickable class="submenu-item" aria-haspopup="menu" @click.stop>
            <q-item-section>[[More]]</q-item-section>
            <q-item-section side><q-icon name="sym_o_chevron_right"></q-icon></q-item-section>
            <q-menu auto-close anchor="top left" self="top right" class="submenu" max-height="95vh">
              <q-list style="min-width: 200px">
                <q-item v-if="props.row.can_start_headless && props.row.status !== 'running'"
                        clickable @click="() => $parent.$emit('start_headless', props.row)">
                  <q-item-section>[[Start without a window]]</q-item-section>
                </q-item>
                <q-item clickable @click="() => $parent.$emit('connect', props.row)">
                  <q-item-section>[[Connect a script…]]</q-item-section>
                </q-item>
                <q-item clickable @click="() => $parent.$emit('history', props.row)">
                  <q-item-section>[[History of starts…]]</q-item-section>
                </q-item>
                <q-item clickable @click="() => $parent.$emit('visits', props.row)">
                  <q-item-section>[[Import browsing history…]]</q-item-section>
                </q-item>
                <q-separator></q-separator>
                <q-item v-if="props.row.can_renew" clickable
                        @click="() => $parent.$emit('fingerprint', props.row)">
                  <q-item-section>[[New fingerprint…]]</q-item-section>
                </q-item>
                <q-item clickable :disable="!props.row.can_reset"
                        @click="() => $parent.$emit('reset', props.row)">
                  <q-item-section>[[Reset browser data…]]</q-item-section>
                </q-item>
              </q-list>
            </q-menu>
          </q-item>
          <q-separator></q-separator>
          <q-item clickable class="bad" @click="() => $parent.$emit('delete', props.row)">
            <q-item-section>[[Delete]]</q-item-section>
          </q-item>
        </q-list>
      </q-menu>
    </q-btn>
  </div>
</q-td>
"""

# A long list draws only the rows in sight, 48 px each.
# Trap: a cell that spans a column hidden by theme.css makes Chrome add an empty column, and the
# table gets narrower than the page.
PROXY_COLUMN_WIDTH_BY_CLASS: dict[str, str] = {
    'col-label': '1240',
    'col-used': '(/^(en|zh|ja|ko)/.test($q.lang.isoName) ? 1090 : 1140)',
}
HIDDEN_COLUMN_COUNT = ' + '.join([
    "props.cols.filter((col) => col.classes?.endsWith(' unseen')).length",
    *(
        f"props.cols.some((col) => col.classes === '{name}' && $q.screen.width < {width})"
        for name, width in PROXY_COLUMN_WIDTH_BY_CLASS.items()
    ),
])
PROXY_CHILDREN_TEMPLATE = f"""
<q-tr v-if="props.row.is_expanded" class="row-children">
  <q-td :colspan="props.cols.length + 1 - ({HIDDEN_COLUMN_COUNT})">
    <div class="children" role="group"
         :aria-label="'[[Profiles of {{name}}]]'.replace('{{name}}', () => props.row.host)">
      <div class="children-bar">
        <span class="cut" role="status">{{{{ props.row.children_text }}}}</span>
        <q-btn v-if="props.row.is_checking_children" flat no-caps label="[[Stop]]" class="btn-link"
               @click="() => $parent.$emit('stop_children', props.row)"></q-btn>
        <q-btn v-else-if="props.row.children.length" flat no-caps label="[[Check all]]"
               class="btn-link" :disable="props.row.checking"
               @click="() => $parent.$emit('check_children', props.row)"></q-btn>
        <q-btn v-if="props.row.renew_count && !props.row.is_checking_children" flat no-caps
               :label="'[[New IP for {{count}}]]'.replace('{{count}}', props.row.renew_count)"
               class="btn-link"
               title="[[For the failed profiles and those with the same IP]]"
               @click="() => $parent.$emit('renew_failed', props.row)"></q-btn>
        <q-btn v-if="props.row.keep_count" flat no-caps class="btn-link"
               :label="'[[Keep one IP for {{count}}]]'.replace('{{count}}', props.row.keep_count)"
               title="[[Each of them gets an IP of its own at its next start]]"
               @click="() => $parent.$emit('keep_children', props.row)"></q-btn>
        <q-btn v-if="props.row.is_ip_shared" flat no-caps label="[[New IP]]" class="btn-link"
               :disable="props.row.checking" @click="() => $parent.$emit('rotate', props.row)">
        </q-btn>
        <q-btn flat no-caps label="[[Use for profiles…]]" class="btn-link"
               @click="() => $parent.$emit('use', props.row)"></q-btn>
      </div>
      <q-virtual-scroll v-if="props.row.children.length" :key="props.row.proxy_id"
                        :items="props.row.children" :virtual-scroll-item-size="48"
                        class="children-list" v-slot="{{ item: child }}">
        <div class="child" :key="child.profile_id">
          <div class="child-name">
            <span class="state" :title="child.is_running ? '[[Running]]' : ''">
              <span v-if="child.is_running" class="dot"></span>
            </span>
            <button type="button" class="text-button name cut"
                    @click="() => $parent.$emit('open_child', child)">{{{{ child.name }}}}</button>
          </div>
          <div class="two-lines" :title="child.location_title">
            <div class="first-line">
              <q-spinner v-if="child.is_busy" size="12px"></q-spinner>
              <span class="cut" :class="child.location_class">{{{{ child.location_text }}}}</span>
            </div>
            <div v-if="child.ip || child.session_text" class="second-line">
              <span class="cut">{{{{ child.ip }}}}<template
                v-if="child.ip && child.session_text"> · </template><span
                :class="child.session_class">{{{{ child.session_text }}}}</span></span>
            </div>
          </div>
          <div class="two-lines">
            <div class="first-line">
              <span class="cut" :class="child.check_class">{{{{ child.check_text }}}}</span>
            </div>
            <div v-if="child.check_note" class="second-line">
              <span class="cut">{{{{ child.check_note }}}}</span>
            </div>
          </div>
          <div class="row-actions">
            <q-btn v-if="props.row.has_own_exits" flat no-caps label="[[New IP]]"
                   class="btn-row" :disable="child.is_busy" :title="child.renew_title"
                   :aria-label="'[[New IP for {{name}}]]'.replace('{{name}}', () => child.name)"
                   @click="() => $parent.$emit('renew_child', child)"></q-btn>
            <q-btn v-if="props.row.has_own_exits" flat icon="sym_o_refresh" class="btn-icon"
                   :disable="child.is_busy"
                   :aria-label="'[[Check {{name}}]]'.replace('{{name}}', () => child.name)"
                   title="[[Check]]"
                   @click="() => $parent.$emit('check_child', child)"></q-btn>
            <q-btn flat icon="sym_o_swap_horiz" class="btn-icon" title="[[Change proxy…]]"
                   :aria-label="'[[Change proxy of {{name}}]]'
                     .replace('{{name}}', () => child.name)"
                   @click="() => $parent.$emit('move_child', child)"></q-btn>
          </div>
        </div>
      </q-virtual-scroll>
    </div>
  </q-td>
</q-tr>
"""

PROXY_BODY_SLOT = f"""
<q-tr :props="props" :class="{{ selected: props.selected }}">
  <q-td class="q-table--col-auto-width">
    <q-checkbox {PICK_ROWS_HANDLERS}
                :aria-label="'[[Select {{name}}]]'
                  .replace('{{name}}', () => props.row.host)"></q-checkbox>
  </q-td>
  <q-td key="location" :props="props">
    <div class="two-lines place" :title="props.row.location_title">
      <button v-if="props.row.is_expandable" type="button" class="text-button toggle"
              :aria-expanded="props.row.is_expanded ? 'true' : 'false'"
              :aria-label="'[[Profiles of {{name}}]]'.replace('{{name}}', () => props.row.host)"
              :data-expand="props.row.proxy_id"
              @click="() => $parent.$emit('expand', props.row)">
        <q-icon name="sym_o_chevron_right" size="18px"></q-icon></button>
      <div class="first-line">
        <q-spinner v-if="props.row.checking" size="12px"></q-spinner>
        <span class="cut name" :class="props.row.location_class">
          {{{{ props.row.place_text }}}}</span>
      </div>
      <div v-if="props.row.ip || props.row.reasons.length" class="second-line">
        <span class="cut">{{{{ props.row.ip }}}}<template
          v-for="(reason, index) in props.row.reasons"><template
            v-if="index || props.row.ip"> · </template><span
            :class="reason.tone">{{{{ reason.text }}}}</span></template></span>
      </div>
    </div>
  </q-td>
  <q-td key="address" :props="props">
    <div class="two-lines">
      <div class="first-line">
        <button type="button" class="text-button host" :title="props.row.address"
                :data-proxy="props.row.proxy_id" @click="() => $parent.$emit('edit', props.row)">
          <span class="cut">{{{{ props.row.short_host }}}}</span>
          <span>{{{{ props.row.port }}}}</span></button>
        <q-btn flat icon="sym_o_content_copy" class="btn-icon line-tool"
               :data-copy="props.row.proxy_url"
               :aria-label="'[[Copy {{name}}]]'.replace('{{name}}', () => props.row.host)"
               :title="props.row.copy_hint"
               :data-copy-note="props.row.copy_note"></q-btn>
      </div>
      <div class="second-line"><span class="cut">{{{{ props.row.details }}}}</span></div>
    </div>
  </q-td>
  <q-td key="tags" :props="props">
    <div class="two-lines">
      <div v-if="props.row.label" class="first-line">
        <span class="cut">{{{{ props.row.label }}}}</span>
      </div>
      <div v-if="props.row.all_tags" class="second-line">{TAGS_TEMPLATE}</div>
    </div>
  </q-td>
  <q-td key="last_check" :props="props">
    <div class="two-lines">
      <div class="first-line">
        <span class="cut" :class="props.row.check_class">{{{{ props.row.check_text }}}}</span>
      </div>
      <div v-if="props.row.check_note" class="second-line">
        <span class="cut">{{{{ props.row.check_note }}}}</span>
      </div>
    </div>
  </q-td>
  <q-td key="used_by" :props="props">
    <div class="two-lines">
      <div class="first-line">
        <span class="cut" :class="{{muted: !props.row.first_user}}">
          {{{{ props.row.first_user || '—' }}}}</span>
      </div>
      <div v-if="props.row.other_users" class="second-line">
        <span class="cut" :title="props.row.used_by">{{{{ props.row.other_users }}}}</span>
      </div>
    </div>
  </q-td>
  <q-td key="actions" :props="props">
    <div class="row-actions">
      <q-btn flat no-caps label="[[verb|Check]]" class="btn-row" :disable="props.row.checking"
             :aria-label="'[[Check {{name}}]]'.replace('{{name}}', () => props.row.host)"
             @click="() => $parent.$emit('check', props.row)"></q-btn>
      <q-btn flat icon="sym_o_more_vert" class="btn-icon row-menu"
             :aria-label="'[[More actions for {{name}}]]'
               .replace('{{name}}', () => props.row.host)">
        <q-menu auto-close anchor="bottom right" self="top right">
          <q-list style="min-width: 200px">
            <q-item clickable @click="() => $parent.$emit('edit', props.row)">
              <q-item-section>[[Edit]]</q-item-section>
            </q-item>
            <q-item clickable @click="() => $parent.$emit('use', props.row)">
              <q-item-section>[[Use for profiles…]]</q-item-section>
            </q-item>
            <q-item v-if="props.row.rotate_url" clickable
                    @click="() => $parent.$emit('rotate', props.row)">
              <q-item-section>[[New IP]]</q-item-section>
            </q-item>
            <q-item clickable :data-copy="props.row.proxy_url"
                    :data-copy-note="props.row.copy_note">
              <q-item-section>{{{{ props.row.copy_hint }}}}</q-item-section>
            </q-item>
            <q-item v-if="props.row.has_password" clickable :data-copy="props.row.address"
                    data-copy-note="[[Copied without the password]]">
              <q-item-section>[[Copy without the password]]</q-item-section>
            </q-item>
            <q-separator></q-separator>
            <q-item clickable class="bad" @click="() => $parent.$emit('delete', props.row)">
              <q-item-section>[[Delete…]]</q-item-section>
            </q-item>
          </q-list>
        </q-menu>
      </q-btn>
    </div>
  </q-td>
</q-tr>
{PROXY_CHILDREN_TEMPLATE}
"""

# The label of an option is 'DE  Berlin  198.51.100.1\nsocks5://user@host:1080': select.js searches
# the whole label, the field shows its first line.
PROXY_OPTION_LABEL = "(option) => option.label.split('\\n')[0]"
PROXY_OPTION_SLOT = """
<q-item v-bind="props.itemProps">
  <q-item-section>
    <q-item-label class="cut">{{ props.opt.label.split('\\n')[0] }}</q-item-label>
    <q-item-label v-if="props.opt.label.includes('\\n')" class="mono muted cut">
      {{ props.opt.label.split('\\n')[1] }}
    </q-item-label>
  </q-item-section>
</q-item>
"""

# The label of an option is 'Auto: Desktop · NVIDIA GeForce RTX 3060 · Ryzen 5 5600', wider than the
# field, and Chrome cuts the end of an input. The list shows it whole.
DEVICE_OPTION_LABEL = (
    '(option) => option.label'
    ".replace(/^((?:[^·]+[:：] ?)?(?:[[Desktop]]|[[Laptop]])) · .+ · /, '$1 · ')"
)
DEVICE_OPTION_SLOT = """
<q-item v-bind="props.itemProps">
  <q-item-section>
    <q-item-label>{{ props.opt.label }}</q-item-label>
  </q-item-section>
</q-item>
"""

RESULT_BODY_SLOT = f"""
<q-tr :props="props" class="result-row" :class="{{selected: props.selected}}" tabindex="0"
      @click="() => $parent.$emit('open', props.row)"
      @keydown.enter.self="() => $parent.$emit('open', props.row)">
  <q-td class="q-table--col-auto-width" @click.stop>
    {ROW_COLOR_TEMPLATE}
    <q-checkbox {PICK_ROWS_HANDLERS}
                :aria-label="'[[Select {{name}}]]'
                  .replace('{{name}}', () => props.row.profile)"></q-checkbox>
  </q-td>
  <q-td key="outcome" :props="props">
    <div v-if="props.row.can_mark" class="first-line">
      <q-btn flat no-caps class="btn-state" :class="props.row.look"
             title="[[Mark as…]]" @click.stop
             :aria-label="`${{props.row.outcome}}: ${{props.row.profile}}, [[Mark as…]]`">
        <i class="state-dot"></i>
        <span class="cut">{{{{ props.row.outcome }}}}</span>
        <q-icon name="sym_o_expand_more"></q-icon>
        <q-menu auto-close>
          <q-list>
            <q-item v-if="props.row.verdict !== 'success'" clickable
                    @click="() => $parent.$emit('act', {{run_id: props.row.run_id,
                                                        name: 'success'}})">
              <q-item-section>[[Mark as success]]</q-item-section>
            </q-item>
            <q-item v-if="props.row.verdict !== 'failed'" clickable
                    @click="() => $parent.$emit('act', {{run_id: props.row.run_id,
                                                        name: 'failed'}})">
              <q-item-section>[[Mark as failed]]</q-item-section>
            </q-item>
            <q-item v-if="props.row.verdict !== 'unclear'" clickable
                    @click="() => $parent.$emit('act', {{run_id: props.row.run_id,
                                                        name: 'unclear'}})">
              <q-item-section>[[Mark as unclear]]</q-item-section>
            </q-item>
          </q-list>
        </q-menu>
      </q-btn>
    </div>
    <div v-else class="state-line first-line" :class="props.row.look">
      <i class="state-dot"></i>
      <span class="cut">{{{{ props.row.outcome }}}}</span>
    </div>
  </q-td>
  <q-td key="profile" :props="props">
    <div class="first-line"><span class="cut name">{{{{ props.row.profile }}}}</span></div>
  </q-td>
  <q-td v-for="col in props.cols.filter(col => col.name.startsWith('given_'))" :key="col.name"
        :props="props">
    <div class="first-line"><span class="cut">{{{{ props.row[col.name] }}}}</span></div>
  </q-td>
  <q-td key="task" :props="props">
    <div class="first-line">
      <span class="cut" :data-full="props.row.task_text">{{{{ props.row.task }}}}</span>
    </div>
  </q-td>
  <q-td v-if="!props.row.has_found
              && props.cols.some(col => col.name.startsWith('found_'))"
        :colspan="props.cols.filter(col => (col.name.startsWith('found_') || col.name === 'remark')
                                           && !col.classes?.includes('unseen')).length">
    <div class="cut clamped" :class="props.row.found_look">{{{{ props.row.remark }}}}</div>
  </q-td>
  <template v-else>
    <q-td v-for="col in props.cols.filter(col => col.name.startsWith('found_'))" :key="col.name"
          :props="props">
      <div class="first-line"><span class="cut">{{{{ props.row[col.name] }}}}</span></div>
    </q-td>
    <q-td key="remark" :props="props">
      <div class="cut clamped muted">{{{{ props.row.remark }}}}</div>
    </q-td>
  </template>
  <q-td key="found" :props="props">
    <div v-if="props.row.has_found" class="first-line">
      <span class="cut" :data-full="props.row.found_full">{{{{ props.row.found }}}}</span>
    </div>
    <div v-else class="cut clamped" :class="props.row.found_look">{{{{ props.row.remark }}}}</div>
  </q-td>
  <q-td key="used" :props="props">
    <div class="first-line"><span class="cut muted">{{{{ props.row.used }}}}</span></div>
  </q-td>
  <q-td key="cost" :props="props">
    <div class="first-line"><span class="cut muted">{{{{ props.row.cost_text }}}}</span></div>
  </q-td>
  <q-td key="duration" :props="props">
    <div class="first-line"><span class="cut muted">{{{{ props.row.duration_text }}}}</span></div>
  </q-td>
  <q-td key="started" :props="props">
    <div class="first-line"><span class="cut muted">{{{{ props.row.started_text }}}}</span></div>
  </q-td>
  <q-td key="actions" :props="props" @click.stop>
    <q-btn flat icon="sym_o_more_vert" class="btn-icon"
           :aria-label="'[[More actions for {{name}}]]'
             .replace('{{name}}', () => props.row.profile)">
      <q-menu auto-close anchor="bottom right" self="top right">
        <q-list style="min-width: 192px">
          <q-item clickable @click="() => $parent.$emit('open', props.row)">
            <q-item-section>[[Open the run]]</q-item-section>
          </q-item>
          <q-item v-if="props.row.can_retry" clickable
                  @click="() => $parent.$emit('act', {{run_id: props.row.run_id, name: 'retry'}})">
            <q-item-section>[[Try again]]</q-item-section>
          </q-item>
          <q-separator></q-separator>
          <q-item clickable class="bad"
                  @click="() => $parent.$emit('act', {{run_id: props.row.run_id, name: 'delete'}})">
            <q-item-section>[[Delete…]]</q-item-section>
          </q-item>
        </q-list>
      </q-menu>
    </q-btn>
  </q-td>
</q-tr>
"""

TASK_BODY_SLOT = """
<q-tr :props="props" class="task-row" tabindex="0"
      @click="() => $parent.$emit('open', props.row)"
      @keydown.enter.self="() => $parent.$emit('open', props.row)">
  <q-td key="picture" :props="props">
    <div v-if="props.row.picture" class="task-picture">
      <img :src="props.row.picture" alt="" loading="lazy">
    </div>
  </q-td>
  <q-td key="task" :props="props">
    <div class="first-line">
      <span class="cut task-name"
            :class="{clamped: !props.row.prompt_start}">{{ props.row.title }}</span>
    </div>
    <div class="hint cut clamped" :data-full="props.row.prompt">{{ props.row.prompt_start }}</div>
  </q-td>
  <q-td key="now" :props="props">
    <div class="state-line first-line" :class="props.row.look">
      <i class="state-dot" :class="{beats: props.row.is_working}"></i>
      <span class="cut" :class="{'full-list': props.row.outcomes}"
            :data-full="props.row.outcomes">{{ props.row.now }}</span>
    </div>
    <div class="hint cut clamped" :data-full="props.row.detail">{{ props.row.detail }}</div>
  </q-td>
  <q-td key="next" :props="props">
    <div class="first-line">
      <span class="cut" :class="props.row.next_look">{{ props.row.next }}</span>
    </div>
    <div v-if="props.row.plan" class="second-line" :class="{warn: props.row.plan_reason}">
      <span class="cut" :class="{'full-list': props.row.plan_reason}"
            :data-full="props.row.plan_reason">{{ props.row.plan }}</span>
    </div>
  </q-td>
  <q-td key="cost" :props="props">
    <div class="first-line"><span class="cut">{{ props.row.cost }}</span></div>
    <div v-if="props.row.run_cost" class="second-line run-cost">
      <span class="cut">{{ props.row.run_cost }}</span>
    </div>
  </q-td>
  <q-td key="actions" :props="props" @click.stop>
    <div class="row-actions">
      <q-btn flat no-caps :label="props.row.button_title"
             class="btn-default btn-row" :title="props.row.button_hint"
             :class="{warn: ['answer', 'give_back'].includes(props.row.button)}"
             :aria-label="`${props.row.button_title}: ${props.row.title}`"
             @click="() => $parent.$emit('act', {task_id: props.row.task_id,
                                                 name: props.row.button})"></q-btn>
      <q-btn flat icon="sym_o_more_vert" class="btn-icon"
             :aria-label="'[[More actions for {name}]]'.replace('{name}', () => props.row.title)">
        <q-menu auto-close anchor="bottom right" self="top right" max-height="95vh">
          <q-list style="min-width: 208px">
            <template v-for="(item, index) in props.row.menu" :key="index">
              <q-separator v-if="!item.name"></q-separator>
              <q-item v-else clickable :class="{bad: item.name === 'delete'}"
                      @click="() => $parent.$emit('act',
                                                  {task_id: props.row.task_id, name: item.name})">
                <q-item-section>{{ item.title }}</q-item-section>
              </q-item>
            </template>
          </q-list>
        </q-menu>
      </q-btn>
    </div>
  </q-td>
</q-tr>
"""

RUN_BODY_SLOT = """
<q-tr :props="props" class="result-row" tabindex="0"
      @click="() => $parent.$emit('open', props.row)"
      @keydown.enter.self="() => $parent.$emit('open', props.row)">
  <q-td key="color" :props="props">
    <i class="run-color" :style="{background: props.row.color || 'var(--line)'}"></i>
  </q-td>
  <q-td key="profile" :props="props">
    <div class="first-line"><span class="cut name">{{ props.row.profile }}</span></div>
  </q-td>
  <q-td v-for="col in props.cols.filter(col => col.name.startsWith('given_'))" :key="col.name"
        :props="props">
    <div class="first-line"><span class="cut">{{ props.row[col.name] }}</span></div>
  </q-td>
  <q-td key="outcome" :props="props">
    <div class="state-line first-line" :class="props.row.look">
      <i class="state-dot" :class="{beats: props.row.is_working}"></i>
      <span class="cut">{{ props.row.outcome }}</span>
    </div>
  </q-td>
  <q-td key="words" :props="props">
    <div class="cut clamped" :class="props.row.words_look">{{ props.row.words }}</div>
  </q-td>
  <q-td v-if="props.row.found_count && !props.row.has_found"
        :colspan="props.cols.filter(col => col.name.startsWith('found_')
                                           && !col.classes?.includes('unseen')).length">
    <div class="cut clamped" :class="props.row.words_look">{{ props.row.words }}</div>
  </q-td>
  <template v-else>
    <q-td v-for="col in props.cols.filter(col => col.name.startsWith('found_'))" :key="col.name"
          :props="props">
      <div class="first-line"><span class="cut">{{ props.row[col.name] }}</span></div>
    </q-td>
  </template>
  <q-td key="time" :props="props"><div class="cut muted">{{ props.row.time }}</div></q-td>
  <q-td key="actions" :props="props" @click.stop>
    <div class="row-actions">
      <q-btn v-if="props.row.button === 'check'" flat no-caps label="[[Is it right?]]"
             class="btn-quiet btn-row warn" icon-right="sym_o_expand_more"
             :aria-label="'[[Is the run of {name} right?]]'.replace('{name}',
                                                                    () => props.row.profile)">
        <q-menu auto-close anchor="bottom right" self="top right">
          <div class="menu-words">{{ props.row.words }}</div>
          <q-list>
            <q-item clickable
                    @click="() => $parent.$emit('act', {run_id: props.row.run_id,
                                                        name: 'success'})">
              <q-item-section>[[It is right]]</q-item-section>
            </q-item>
            <q-item clickable
                    @click="() => $parent.$emit('act', {run_id: props.row.run_id,
                                                        name: 'failed'})">
              <q-item-section>[[It failed]]</q-item-section>
            </q-item>
          </q-list>
        </q-menu>
      </q-btn>
      <q-btn v-else-if="props.row.button" flat no-caps :label="props.row.button_title"
             class="btn-quiet btn-row" :class="{warn: props.row.button !== 'retry'}"
             :aria-label="`${props.row.button_title}: ${props.row.profile}`"
             @click="() => $parent.$emit('act', {run_id: props.row.run_id,
                                                 name: props.row.button})"></q-btn>
      <q-btn flat icon="sym_o_more_vert" class="btn-icon"
             :aria-label="'[[More actions for {name}]]'.replace('{name}', () => props.row.profile)">
        <q-menu auto-close anchor="bottom right" self="top right" max-height="95vh">
          <q-list style="min-width: 192px">
            <template v-for="(item, index) in props.row.menu" :key="index">
              <q-separator v-if="!item.name"></q-separator>
              <q-item v-else clickable :class="{bad: item.name === 'delete'}"
                      @click="() => $parent.$emit('act',
                                                  {run_id: props.row.run_id, name: item.name})">
                <q-item-section>{{ item.title }}</q-item-section>
              </q-item>
            </template>
          </q-list>
        </q-menu>
      </q-btn>
    </div>
  </q-td>
</q-tr>
"""

VALUE_HEADER_SLOT = f"""
<q-tr>
  <q-th v-for="col in props.cols" :key="col.name" :props="props"
        :data-column="col.width_name || col.name">
    <div class="cell">
      <span class="cut">{{{{ col.label }}}}</span>
      <template v-if="col.name !== 'profile'">
        <q-btn v-if="col.is_secret" flat icon="sym_o_visibility" class="btn-icon"
               title="[[Show or hide the passwords]]" aria-label="[[Show or hide the passwords]]"
               @click="() => $parent.$emit('reveal')"></q-btn>
        <q-btn flat icon="sym_o_vertical_align_bottom" class="btn-icon"
               title="[[Put the first value into all rows]]"
               :aria-label="'[[Put the first {{name}} into all rows]]'
                 .replace('{{name}}', () => col.label)"
               @click="() => $parent.$emit('fill', col.label)"></q-btn>
      </template>
    </div>{COLUMN_EDGE_TEMPLATE.replace('COLUMN', 'col')}
  </q-th>
</q-tr>
"""

VALUE_BODY_SLOT = r"""
<q-tr :props="props">
  <q-td key="profile" :props="props">
    <div class="cut">{{ props.row.title }}</div>
  </q-td>
  <q-td v-for="(col, index) in props.cols.slice(1)" :key="col.name" :props="props">
    <input :class="{secret: col.is_secret}" placeholder="[[empty]]" autocomplete="off"
           spellcheck="false" :aria-label="`${col.label}, ${props.row.title}`"
           :data-cell="`${props.rowIndex}-${index}`" :value="props.row.text_by_name[col.label]"
           @input="(event) => {
             const text = event.target.value;
             props.row.text_by_name[col.label] = text;
             $parent.$emit('text', {row_id: props.row.row_id, name: col.label, text});
           }"
           @paste="(event) => {
             const text = event.clipboardData.getData('text/plain');
             if (!/[\t\r\n]/.test(text)) return;
             event.preventDefault();
             $parent.$emit('cells', {row_index: props.rowIndex, name: col.label, text});
           }"
           @keydown="(event) => {
             const step = {ArrowUp: -1, ArrowDown: 1, Enter: event.shiftKey ? -1 : 1}[event.key];
             if (!step || event.isComposing) return;
             event.preventDefault();
             const next = event.target.closest('table')
               .querySelector(`[data-cell='${props.rowIndex + step}-${index}']`);
             if (next) { next.focus(); next.select(); }
           }">
  </q-td>
</q-tr>
"""

OFFER_BODY_SLOT = """
<q-tr :props="props" :class="{selected: props.selected}" tabindex="0"
      @click="props.selected = true" @keydown.enter="props.selected = true">
  <q-td auto-width></q-td>
  <q-td v-for="col in props.cols" :key="col.name" :props="props"
        :title="props.row[`${col.name}_hint`]">
    <div v-if="col.name === 'title'" class="offer-title">
      <span class="cut">{{ props.row.title }}</span>
      <span v-if="props.row.mark" class="tag">{{ props.row.mark }}</span>
    </div>
    <div v-else class="cut">{{ props.row[`${col.name}_text`] }}</div>
  </q-td>
</q-tr>
"""

HISTORY_ROW_SLOT = """
<q-tr v-if="props.row.day" class="day">
  <q-td colspan="6">{{ props.row.day }}</q-td>
</q-tr>
<q-tr>
  <q-td>{{ props.row.time }}</q-td>
  <q-td :class="props.row.length_class" :title="props.row.length_title">
    {{ props.row.length }}
  </q-td>
  <q-td v-if="props.row.place" :colspan="props.row.ip ? 1 : 2">
    <div :class="props.row.place_class">{{ props.row.place }}</div>
    <div v-for="text in props.row.exit_changes" class="hint warn">{{ text }}</div>
  </q-td>
  <q-td v-if="props.row.ip" class="muted" :title="props.row.full_ip">{{ props.row.ip }}</q-td>
  <q-td v-if="props.row.text" class="muted" :colspan="props.row.ip ? 2 : 4">
    {{ props.row.text }}
  </q-td>
  <template v-else>
    <q-td>
      <div>{{ props.row.device }}</div>
      <div v-for="text in props.row.device_changes" class="hint warn">{{ text }}</div>
    </q-td>
    <q-td>
      <div>{{ props.row.browser }}</div>
      <div v-if="props.row.mode" class="hint">{{ props.row.mode }}</div>
      <div v-for="text in props.row.browser_changes" class="hint warn">{{ text }}</div>
      <template v-if="props.row.extension_changes">
        <div class="hint">{{ props.row.extensions }}</div>
        <div v-for="text in props.row.extension_changes" class="hint warn">{{ text }}</div>
      </template>
    </q-td>
  </template>
</q-tr>
"""

# A narrow window has no room for the columns of the proxy and the note.
IMPORT_NAME_SLOT = """
<q-td :props="props">
  {{ props.value }}
  <div class="import-proxy hint">{{ props.row.proxy }}</div>
  <div class="import-note" :class="{ bad: props.row.is_bad }">{{ props.row.note }}</div>
</q-td>
"""
IMPORT_NOTE_SLOT = """
<q-td :props="props">
  <span class="notice-text" :class="{ bad: props.row.is_bad }">{{ props.value }}</span>
</q-td>
"""
TRASH_ACTIONS_SLOT = """
<q-td :props="props">
  <div class="trash-actions">
    <q-btn flat no-caps class="btn-link" :label="props.row.restore_title"
           @click="() => $parent.$emit('restore', props.row)"></q-btn>
    <q-btn flat no-caps class="btn-link bad" :label="props.row.delete_title"
           @click="() => $parent.$emit('delete', props.row)"></q-btn>
  </div>
</q-td>
"""
