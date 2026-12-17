// Exercise the uncompiled dialog with a small SDK stand-in. No npm install.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const source = fs.readFileSync(require.resolve('../desktop/plugin.js'), 'utf8')
let index, items, applied, preview, eventHandler
const invalidations = []
const drafts = []
const settings = { base_url: 'http://localhost:9932', model: 'drama3', profile: 'fish', chunk_chars: 200, seed: 42, n_predict: 2048 }
const data = {
  'llamacpp-tts-status': { ok: true, api: 7, settings },
  'llamacpp-tts-voices': { ok: true, voices: [{ id: 'sample', title: 'Sample', original_title: 'Sample', original_description: 'Original description', custom_name: '', custom_note: '' }] },
  'llamacpp-tts-models': { ok: true, models: [
    { id: 'drama3', profile: 'fish', audio: true },
    { id: 'generic', profile: 'basic', audio: null },
    { id: 'stt', profile: 'basic', audio: false }
  ] }
}
const status = data['llamacpp-tts-status']
const live = { ...data['llamacpp-tts-models'], base_url: settings.base_url, online: true, preferred: 'drama3' }
status.router = live
function jsx(type, props) { items.push(props); return props }
const {VoiceDialog: dialog, Chip} = vm.runInNewContext(source.slice(source.indexOf('const ID ='), source.indexOf('export default')) + '\npreviewVoice = capturePreview; ({VoiceDialog, Chip})', {
  capturePreview: (...args) => { preview = args },
  jsx, jsxs: jsx, atom: x => x, useValue: x => x, cn: () => '', usePluginI18n: () => x => x,
  useState(value) {
    const id = index++
    if (!(id in drafts)) drafts[id] = value
    return [drafts[id], v => { drafts[id] = v }]
  },
  useRef: () => ({}), useEffect: f => f(),
  host: {onEvent: (name, handler) => { assert.equal(name, 'plugin.llamacpp-tts.settings.changed'); eventHandler = handler; return () => {} }},
  queryClient: {invalidateQueries: ({queryKey}) => invalidations.push(queryKey[0])},
  useQuery: q => ({data: data[q.queryKey[0]]}),
  useMutation: () => ({ mutate: p => { applied = p } }),
  Tip: 0, Dialog: 1, DialogContent: 2, DialogFooter: 3, DialogHeader: 4, DialogTitle: 5
})
function render() { items = []; index = 0; dialog({}) }
const label = name => items.find(p => p.children === name)
const select = name => items.find(p => p['aria-label'] === name)
render()
assert(label('voicesHeading') && label('seed') && label('cloudHeading'))
assert.equal(select('modelLabel').children.map(p => p.value).join(','), 'drama3,generic')
select('modelLabel').onChange({target: {value: 'generic'}})
render()
assert(label('applyFirst') && label('▶ previewButton').disabled)
label('applyButton').onClick()
assert.equal(applied.settings.model, 'generic')
assert(!('seed' in applied.settings || 'n_predict' in applied.settings || applied.voice))
Object.assign(settings, applied.settings, {profile: 'basic'})
render()
assert(!label('voicesHeading') && !label('seed') && !label('cloudHeading') && !label('cloneHeading'))
assert(label('basicHint') && !label('▶ previewButton').disabled)
assert.equal(select('streamToggle').value, 'wav')
assert(select('streamToggle').disabled)
select('modelLabel').onChange({target: {value: 'drama3'}})
render()
label('applyButton').onClick()
Object.assign(settings, applied.settings, {profile: 'fish'})
render()
assert(label('Sample') && label('cloneHeading') && label('cloudHeading') && label('seed'))
console.log('Dialog switch Fish → Basic → Fish passed')

const edit = url => items.find(p => p.placeholder === 'http://127.0.0.1:9932').onChange(url)
const offline = url => ({ok: true, base_url: url, online: false, models: []})
const chip = () => { items = []; Chip(); return items.find(p => p.type === 'button').children }
const bad = 'http://localhost:9931'
const other = 'http://localhost:9930'
status.selected = {mode: 'voice', title: 'Sample'}
settings.base_url = bad
status.router = offline(bad)
drafts.length = 0
render()
assert(label('offlineHint') && select('modelLabel').value === '')
assert(!label('voicesHeading') && !label('seed') && label('applyButton').disabled)
assert(chip().includes('statusOffline'))
render()
edit(other)
render()
assert(label('unchecked') && select('modelLabel').disabled)
label('refresh').onClick()
data['llamacpp-tts-models'] = offline(other)
render()
assert(label('offlineHint') && !label('voicesHeading'))
edit(live.base_url)
render()
label('refresh').onClick()
render()
assert(!label('Sample')) // Still seeing the wrong URL's response.
data['llamacpp-tts-models'] = live
render()
assert(label('Sample') && label('seed') && label('applyFirst'))
assert(label('▶ previewButton').disabled && !label('applyButton').disabled)
assert(chip().includes('statusOffline'))
status.router = live
settings.base_url = live.base_url
render()
assert(label('Sample') && !label('▶ previewButton').disabled)
assert(chip().includes('Sample'))
status.router = {...live, online: false, cached: true}
render()
assert(label('cachedHint') && select('modelLabel').value === 'drama3')
assert(select('modelLabel').disabled && !label('seed') && !label('Sample'))
assert(chip().includes('statusOffline'))
console.log('Offline, reopen, draft isolation, reconnect and status bar passed')

// A clean dialog follows settings changed by the agent. Keep unsaved URL edits.
drafts.length = 0
status.router = live
status.selected = {mode: 'voice', id: 'sample', title: 'Sample'}
render()
assert(label('●') && label('Sample'))
settings.model = 'generic'
settings.profile = 'basic'
status.selected = {mode: 'none'}
render()
assert(select('modelLabel').value === 'generic' && !label('voicesHeading'))
edit(other)
settings.model = 'drama3'
settings.profile = 'fish'
render()
assert(items.find(p => p.placeholder === 'http://127.0.0.1:9932').value === other)
console.log('Agent synchronization and unsaved draft preservation passed')

drafts.length = 0
status.selected = {mode: 'voice', id: 'saved', title: 'Saved'}
render()
const choose = text => items.find(p => p.onClick && Array.isArray(p.children)
  && JSON.stringify(p.children[1]).includes(text)).onClick()
const play = () => label('▶ previewButton').onClick()
play()
assert.deepEqual(preview, [null, '', true])
items.find(p => p.placeholder === 'previewTextPlaceholder').onChange('Hello')
choose('Sample')
render()
play()
assert.deepEqual(preview, ['sample', 'Hello', true])
select('streamToggle').onChange({target: {value: 'wav'}})
render()
play()
assert.deepEqual(preview, ['sample', 'Hello', false])
choose('defaultVoice')
render()
play()
assert.deepEqual(preview, ['none', 'Hello', false])
choose('defaultVoice')
render()
play()
assert.deepEqual(preview, [null, 'Hello', false])
assert.equal(status.selected.id, 'saved')
assert(label('applyButton').disabled)
console.log('Pending voice, WAV, stream, default and cancel previews passed')

// A change notification invalidates the live queries without changing poll intervals.
chip()
assert.equal(typeof eventHandler, 'function')
invalidations.length = 0
eventHandler({payload: {}})
assert.deepEqual(invalidations, ['llamacpp-tts-status', 'llamacpp-tts-voices', 'llamacpp-tts-models'])
status.selected = {mode: 'none'}
drafts.length = 0
render()
assert(chip().includes('defaultVoiceShort'))
render()
const defaultRow = items.find(p => p.onClick && Array.isArray(p.children)
  && JSON.stringify(p.children[1]).includes('defaultVoice'))
assert.equal(defaultRow.children[0].children, '●')
console.log('Native event refresh and default voice UI passed')

// Edit metadata without selecting a different reference or applying TTS settings.
render()
let pencil = select('voiceEdit')
assert(pencil && !pencil.disabled)
let stopped = false
pencil.onClick({stopPropagation: () => { stopped = true }})
assert(stopped)
render()
assert(label('voiceEditSave').disabled)
const alias = () => items.find(p => p.placeholder === 'Sample' && p.maxLength === 80)
const note = () => items.find(p => p.placeholder === 'Original description' && p.maxLength === 500)
alias().onChange({target: {value: 'Studio'}})
render()
note().onChange({target: {value: 'Notes'}})
render()
assert(!label('voiceEditSave').disabled)
label('voiceEditSave').onClick()
assert.equal(JSON.stringify(applied), JSON.stringify({id: 'sample', custom_name: 'Studio', custom_note: 'Notes'}))
assert(label('applyButton').disabled)
assert.equal(status.selected.mode, 'none')
label('voiceEditCancel').onClick()
render()
assert(!label('voiceEditSave'))
status.api = 6
render()
assert(select('voiceEdit').disabled && label('voiceEditReload'))
assert(!label('backendStaleWarn'))
console.log('Voice edit draft, independent save, cancel, and older backend guard passed')
