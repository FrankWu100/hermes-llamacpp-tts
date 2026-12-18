// Exercise the uncompiled dialog with a small SDK stand-in. No npm install.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const source = fs.readFileSync(require.resolve('../desktop/plugin.js'), 'utf8')
let index, items, applied, preview, eventHandler, sample, stoppedPlayback, activeMutation
const atom = value => ({ get: () => value, set: v => { value = v } })
const invalidations = []
const drafts = []
const settings = { base_url: 'http://localhost:9932', model: 'drama3', profile: 'fish', chunk_chars: 200, seed: 42, n_predict: 2048 }
const runtime = {role: "dashboard", revision: "0.3.9", pid: 1234, loaded_at: 10, config_writer: "modern"}
const data = {
  'llamacpp-tts-status': { ok: true, api: 8, settings, runtime },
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
const {VoiceDialog: dialog, Chip, $playTarget, $phase, statusPath} = vm.runInNewContext(source.slice(source.indexOf('const ID ='), source.indexOf('export default')) + '\npreviewVoice = capturePreview; playSample = captureSample; stopPreview = captureStop; ({VoiceDialog, Chip, $playTarget, $phase, statusPath})', {
  capturePreview: (...args) => { preview = args },
  captureSample: id => { sample = id }, captureStop: () => { stoppedPlayback = true },
  jsx, jsxs: jsx, atom, useValue: x => x.get(), cn: () => '', usePluginI18n: () => x => x,
  useState(value) {
    const id = index++
    if (!(id in drafts)) drafts[id] = value
    return [drafts[id], v => { drafts[id] = v }]
  },
  useRef: () => ({}), useEffect: f => f(), useLayoutEffect: f => f(),
  host: {notify: () => {}, onEvent: (name, handler) => { assert.equal(name, 'plugin.llamacpp-tts.settings.changed'); eventHandler = handler; return () => {} }},
  queryClient: {invalidateQueries: ({queryKey}) => invalidations.push(queryKey[0]), setQueryData: ([key], updater) => { data[key] = updater(data[key]) }},
  useQuery: q => ({data: data[q.queryKey[0]]}),
  useMutation: options => ({ mutate: p => { applied = p; activeMutation = options } }),
  Tip: 0, Dialog: 1, DialogContent: 2, DialogFooter: 3, DialogHeader: 4, DialogTitle: 5
})
function render() { items = []; index = 0; dialog({}) }
const label = name => items.find(p => p.children === name)
const select = name => items.find(p => p['aria-label'] === name)
const previewButton = () => items.find(p => p.label === 'previewButton' || p.label === 'stopPreview')
render()
assert.equal(statusPath, '/status?frontend_revision=' + runtime.revision)
assert(!label('backendRevisionWarn'))
assert(label('voicesHeading') && label('seed') && label('cloudHeading'))
assert.equal(select('modelLabel').children.map(p => p.value).join(','), 'drama3,generic')
select('modelLabel').onChange({target: {value: 'generic'}})
render()
assert(label('applyFirst') && previewButton().disabled)
label('applyButton').onClick()
assert.equal(applied.settings.model, 'generic')
assert(!('seed' in applied.settings || 'n_predict' in applied.settings || applied.voice))
Object.assign(settings, applied.settings, {profile: 'basic'})
render()
assert(!label('voicesHeading') && !label('seed') && !label('cloudHeading') && !label('cloneHeading'))
assert(label('basicHint') && !previewButton().disabled)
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
assert(previewButton().disabled && !label('applyButton').disabled)
assert(chip().includes('statusOffline'))
status.router = live
settings.base_url = live.base_url
render()
assert(label('Sample') && !previewButton().disabled)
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
  && JSON.stringify(p.children.slice(1)).includes(text)).onClick()
const play = () => previewButton().onClick()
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
  && JSON.stringify(p.children.slice(1)).includes('defaultVoice'))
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

// All three actions are uniform native buttons; primary preview uses a line
// icon too. The active action and main player can stop the active session.
status.api = 7
render()
const rowPlay = select('previewTest')
const rowSample = select('previewSample')
pencil = select('voiceEdit')
for (const [button, icon] of [[rowPlay, 'play'], [rowSample, 'waveform'], [pencil, 'settings']]) {
  assert.equal(button.style.width, 28)
  assert.equal(button.style.height, 28)
  assert.equal(button.children.name, icon)
}
assert.equal(previewButton().children.children[0].name, 'play')
rowPlay.onClick({stopPropagation() {}})
assert.equal(preview[0], 'sample')
assert.equal(preview[3], 'row')
rowSample.onClick({stopPropagation() {}})
assert.equal(sample, 'sample')
$playTarget.set({source: 'row', voiceId: 'sample'})
$phase.set('playing')
render()
assert.equal(select('stopPreview').children.name, 'stop')
assert(!select('stopPreview').disabled)
assert(select('previewSample').disabled)
assert.equal(previewButton().label, 'stopPreview')
select('stopPreview').onClick({stopPropagation() {}})
assert(stoppedPlayback)
stoppedPlayback = false
$playTarget.set({source: 'sample', voiceId: 'sample'})
render()
assert(select('previewTest').disabled)
assert.equal(select('stopPreview').children.name, 'stop')
previewButton().onClick()
assert(stoppedPlayback)
$playTarget.set(null)
$phase.set('idle')
render()
assert(!select('previewTest').disabled && !select('previewSample').disabled)
console.log('Uniform line icons and active-only stop controls passed')

// The microphone tooltip is a concise settings affordance, not a dump of
// server details or the user's private local filesystem path.
status.selection_file = 'C:/Users/Example/private/selected-voice.json'
chip()
assert(items.some(p => p.label === 'chipTip'))
assert(!JSON.stringify(items).includes(status.selection_file))
assert(!JSON.stringify(items).includes(settings.base_url))
console.log('Concise status bar tooltip passed')

// Different or missing runtime marker must be visible even when the API
// contract is compatible, but must not lock settings or supported features.
data['llamacpp-tts-status'].api = 8
status.runtime = {...runtime, revision: '0.3.7'}
render()
assert(label('backendRevisionWarn'))
assert(label('UI 0.3.9 · Backend 0.3.7 · PID 1234'))
assert(!previewButton().disabled)
items.find(p => p.type === 'number').onChange({target: {value: '43'}})
render()
assert(!label('applyButton').disabled)
delete status.runtime
render()
assert(label('backendRevisionWarn'))
assert(label('UI 0.3.9 · Backend —'))
assert(!label('applyButton').disabled)
status.runtime = runtime
render()
assert(!label('backendRevisionWarn'))
assert(!label('applyButton').disabled)
console.log('Loaded frontend/backend revision mismatch is advisory and clears on reload')

// Favorites, nested confirmation, and current-reference removal.
drafts.length = 0
status.api = 9
status.runtime = runtime
status.selected = {mode: 'voice', id: 'sample', title: 'Sample'}
data['llamacpp-tts-voices'] = {ok: true, selected: status.selected, voices: [
  {id: 'a', title: 'A', favorite: false, can_delete_files: true},
  {id: 'sample', title: 'Sample', favorite: false, can_delete_files: true},
  {id: 'z', title: 'Z', favorite: true, can_delete_files: false}
]}
render()
const voiceRows = () => items.filter(p => p['data-voice-id'])
assert.equal(voiceRows().map(p => p['data-voice-id']).join(','), 'z,a,sample')
assert(voiceRows()[1].style.borderTop)
const sampleRow = voiceRows().find(p => p['data-voice-id'] === 'sample')
let star = sampleRow.children.find(p => p && p['aria-label'] === 'favoriteVoice')
let starStopped = false
star.onClick({stopPropagation: () => { starStopped = true }})
assert(starStopped)
assert.equal(JSON.stringify(applied), JSON.stringify({id: 'sample', favorite: true}))
activeMutation.onSuccess({ok: true, id: 'sample', favorite: true}, applied)
render()
assert.equal(voiceRows().map(p => p['data-voice-id']).join(','), 'sample,z,a')
assert(label('applyButton').disabled)
assert.equal(data['llamacpp-tts-status'].selected.id, 'sample')
star = voiceRows()[0].children.find(p => p && p['aria-label'] === 'unfavoriteVoice')
assert(star['aria-pressed'])
star.onClick({stopPropagation() {}})
activeMutation.onSuccess({ok: true, id: 'sample', favorite: false}, applied)
render()
assert.equal(voiceRows().map(p => p['data-voice-id']).join(','), 'z,a,sample')
const gear = voiceRows()[2].children.at(-1).children.find(p => p['aria-label'] === 'voiceEdit')
gear.onClick({stopPropagation() {}})
render()
assert(label('voiceRemove'))
const editFooter = items.find(p => Array.isArray(p.children) && p.children.some(c => c?.children === 'voiceRemove')
  && p.children.some(c => c?.children === 'voiceEditCancel') && p.children.some(c => c?.children === 'voiceEditSave'))
assert(editFooter)
label('voiceRemove').onClick()
render()
assert(label('voiceRemoveConfirm') && label('voiceRemoveOnly') && label('voiceRemoveFiles'))
const radio = mode => items.find(p => p.type === 'radio' && p.value === mode)
assert(radio('keep').checked && !radio('files').checked)
radio('files').onChange()
render()
assert(radio('files').checked)
assert(label('voiceDeletePermanently'))
// Cancel confirmation preserves edit and next attempt defaults to keep.
const confirmationCancel = items.filter(p => p.children === 'voiceEditCancel').at(-1)
confirmationCancel.onClick()
render()
assert(!label('voiceRemoveConfirm') && label('voiceEditSave'))
label('voiceRemove').onClick()
render()
assert(radio('keep').checked)
items.filter(p => p.children === 'voiceRemove').at(-1).onClick()
assert.equal(JSON.stringify(applied), JSON.stringify({id: 'sample', delete_files: false}))
activeMutation.onSuccess({ok: true, removed: true, id: 'sample'}, applied)
render()
assert(!label('voiceRemoveConfirm') && !label('voiceEditSave'))
assert.equal(voiceRows().map(p => p['data-voice-id']).join(','), 'z,a')
assert.equal(data['llamacpp-tts-status'].selected.mode, 'none')
// External/nonstandard voice cannot select permanent deletion.
const protectedGear = voiceRows()[0].children.at(-1).children.find(p => p['aria-label'] === 'voiceEdit')
protectedGear.onClick({stopPropagation() {}})
render()
label('voiceRemove').onClick()
render()
assert(radio('files').disabled && label('voiceRemoveProtected'))
// Older backend continues to support edit, but exposes neither new action.
drafts.length = 0
data['llamacpp-tts-status'].api = 8
render()
assert(!select('favoriteVoice') && !select('unfavoriteVoice'))
select('voiceEdit').onClick({stopPropagation() {}})
render()
assert(label('voiceEditSave') && !label('voiceRemove'))
console.log('Favorites, independent selection, native confirmation, safe default, removal and API gating passed')
