// Exercise the uncompiled dialog with a small SDK stand-in. No npm install.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const source = fs.readFileSync(require.resolve('../desktop/plugin.js'), 'utf8')
let index, items, applied, preview, eventHandler, sample, stoppedPlayback, activeMutation, closeCount = 0, addSample, lastRpc
const atom = value => ({ get: () => value, set: v => { value = v } })
const invalidations = []
const drafts = []
const navigations = []
const notifications = []
let statusError = false
const hostApi = {
  navigate: path => navigations.push(path),
  notify: msg => notifications.push(msg),
  onEvent: (name, handler) => { assert.equal(name, 'plugin.llamacpp-tts.settings.changed'); eventHandler = handler; return () => {} }
}
const settings = { base_url: 'http://localhost:9932', model: 'drama3', profile: 'fish', chunk_chars: 200, seed: 42, n_predict: 2048 }
const runtime = {role: "dashboard", revision: "0.3.16", pid: 1234, loaded_at: 10, config_writer: "modern"}
const data = {
  'llamacpp-tts-status': { ok: true, api: 10, settings, runtime },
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
const {VoiceDialog: dialog, Chip, $dialogOpen, $playTarget, $phase, statusPath, setUpdatePreview} = vm.runInNewContext(source.slice(source.indexOf('const ID ='), source.indexOf('export default')) + '\nCTX = {rest: captureRpc}; previewVoice = capturePreview; playSample = captureSample; playCloudSample = captureCloudSample; playCloneSample = captureCloneSample; stopPreview = captureStop; ({VoiceDialog, Chip, $dialogOpen, $playTarget, $phase, statusPath, setUpdatePreview: enabled => { previewUpdateButton = enabled }})', {
  btoa, haptic: () => {}, captureRpc: async (url, options) => { lastRpc = {url, options}; return {ok:true} },
  capturePreview: (...args) => { preview = args },
  captureSample: id => { sample = id }, captureCloudSample: id => { addSample = ['fish', id] }, captureCloneSample: file => { addSample = ['local', file.name] }, captureStop: () => { stoppedPlayback = true },
  jsx, jsxs: jsx, atom, useValue: x => x.get(), cn: (...classes) => classes.filter(Boolean).join(' '), usePluginI18n: () => x => x,
  useState(value) {
    const id = index++
    if (!(id in drafts)) drafts[id] = value
    return [drafts[id], v => { drafts[id] = v }]
  },
  useRef: () => ({}), useEffect: f => f(), useLayoutEffect: f => f(),
  host: hostApi,
  queryClient: {invalidateQueries: ({queryKey}) => invalidations.push(queryKey[0]), setQueryData: ([key], updater) => { data[key] = updater(data[key]) }},
  useQuery: q => ({data: data[q.queryKey[0]], isError: q.queryKey[0] === 'llamacpp-tts-status' && statusError}),
  useMutation: options => ({ mutate: p => { applied = p; activeMutation = options } }),
  Fragment: Symbol('Fragment'), Tip: 0, Dialog: 1, DialogContent: 2, DialogFooter: 3, DialogHeader: 4, DialogTitle: 5
})
function render() { items = []; index = 0; dialog({onClose: () => { closeCount++ }}) }
const label = name => items.find(p => p.children === name)
const select = name => items.find(p => p['aria-label'] === name)
const previewButton = () => items.find(p => p.label === 'previewButton' || p.label === 'stopPreview')
render()
assert.equal(statusPath, '/status?frontend_revision=' + runtime.revision)
assert(!label('backendRevisionWarn'))
assert(label('voicesHeading') && label('previewHeading') && items.find(p => p.label === 'cloneAdd') && !label('seed') && !label('cloudHeading'))
select('advancedHeading').onClick()
render()
assert(label('seed') && label('voicesRoots'))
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
assert(label('Sample') && items.find(p => p.label === 'cloneAdd') && !label('cloudHeading') && label('seed'))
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
assert(label('voicesHeading') && !label('seed') && label('applyButton').disabled && previewButton().disabled)
assert(select('previewTest').disabled && !select('previewSample').disabled && items.find(p => p.label === 'cloneAdd'))
assert(chip().includes('statusOffline'))
render()
edit(other)
render()
assert(label('unchecked') && select('modelLabel').disabled)
select('refresh').onClick({stopPropagation() {}})
data['llamacpp-tts-models'] = offline(other)
render()
assert(label('offlineHint') && label('voicesHeading'))
edit(live.base_url)
render()
select('refresh').onClick({stopPropagation() {}})
render()
assert(label('Sample') && select('modelLabel').value === '' && previewButton().disabled) // local library independent of wrong node response.
data['llamacpp-tts-models'] = live
render()
assert(label('Sample') && !label('seed') && label('applyFirst'))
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
assert(select('modelLabel').disabled && !label('seed') && label('Sample') && previewButton().disabled)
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
items.find(p => p.placeholder === 'previewTextPlaceholder').onChange({target: {value: 'Hello'}})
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
assert.equal(defaultRow.children.at(-1).children.map(p => p.children).join(','), 'defaultVoice,defaultVoiceDescription')
const voiceList = () => items.find(p => p.ref && p.style?.overflowY === 'auto')
assert.equal(defaultRow.style.height, 40)
assert.equal(voiceList().style.height, 5 * defaultRow.style.height + 2)
assert.equal(voiceList().style.flexShrink, 0)
assert(items.filter(p => p['data-voice-id']).every(p => p.style.height === defaultRow.style.height))
assert(defaultRow.style.borderBottom)
assert(items.filter(p => p['data-voice-id']).every(p => p.style.borderBottom === defaultRow.style.borderBottom))
const blank = () => items.find(p => p['data-voice-empty'] === true)
assert.equal(blank().style.height, 120)
assert.equal(blank().style.opacity, 0.025)
assert.equal(blank()['aria-hidden'], true)
const originalRows = data['llamacpp-tts-voices'].voices
data['llamacpp-tts-voices'].voices = Array.from({length: 9}, (_, i) => ({id: 'voice' + i, title: 'Voice ' + i}))
render()
assert.equal(voiceList().children.length, 10)
assert(!blank())
assert.equal(voiceList().children.at(-1).style.borderBottom, 'none')
assert.equal(voiceList().style.height, 202)
assert(items.filter(p => p['data-voice-id']).every(p => p.style.height === 40))
data['llamacpp-tts-voices'].voices = originalRows
console.log('Native event refresh and default voice UI passed')

// Temporary visual-preview override; does not alter update delivery or navigation.
drafts.length = 0
render()
assert(label('pluginUpdate') && !label('pluginUpdate').disabled)
status.plugin_update_available = false
render()
assert(label('pluginUpdate'))
setUpdatePreview(false)
delete status.plugin_update_available

// Native updater handoff: only shown for a known Hermes receipt, no additional RPC.
render()
assert(!label('pluginUpdate'))
status.plugin_update_available = false
render()
assert(!label('pluginUpdate'))
status.plugin_update_available = true
render()
const update = () => label('pluginUpdate')
assert(update() && !update().disabled)
assert.equal(update().style.marginRight, 6)
assert.equal(update().style.borderColor, 'color-mix(in srgb, var(--ui-status-warning, var(--ui-yellow)) 55%, transparent)')
assert.equal(update().style.color, 'var(--ui-status-warning, var(--ui-yellow))')
assert.equal(update().style.backgroundColor, 'color-mix(in srgb, var(--ui-status-warning, var(--ui-yellow)) 12%, transparent)')
assert.doesNotMatch(JSON.stringify(update().style), /--ui-(warm|accent)/)
const footer = items.find(p => p.style?.gap === 6 && Array.isArray(p.children)
  && p.children.some(c => c?.children === 'pluginUpdate'))
assert(footer)
assert.equal(footer.children.filter(Boolean).map(p => p.children).join(','), 'pluginUpdate,applyButton,close')
const updatePath = '/capabilities?tab=plugins&plugin=llamacpp-tts'
let beforeUpdateClose = closeCount
const rpcBeforeUpdate = lastRpc
update().onClick()
assert.equal(navigations.at(-1), updatePath)
assert.equal(closeCount, beforeUpdateClose + 1)
assert.equal(lastRpc, rpcBeforeUpdate)
drafts.length = 0
render()
choose('Sample')
render()
const previousNavigations = navigations.length
beforeUpdateClose = closeCount
update().onClick()
render()
assert(label('discardPrompt') && navigations.length === previousNavigations && closeCount === beforeUpdateClose)
label('keepEditing').onClick()
render()
assert(!label('applyButton').disabled && !label('discardPrompt'))
update().onClick()
render()
label('discardChanges').onClick()
assert.equal(navigations.length, previousNavigations + 1)
assert.equal(closeCount, beforeUpdateClose + 1)
assert.equal(navigations.at(-1), updatePath)
drafts.length = 0
render()
$playTarget.set({source:'main',voiceId:'sample'})
render()
assert(update().disabled)
$playTarget.set(null)
const navigate = hostApi.navigate
hostApi.navigate = undefined
render()
assert(!update())
hostApi.navigate = () => { throw new Error('unavailable') }
render()
beforeUpdateClose = closeCount
update().onClick()
assert.equal(closeCount, beforeUpdateClose)
assert.equal(notifications.at(-1).message, 'pluginUpdateNavigationError')
hostApi.navigate = navigate
statusError = true
render()
assert(!update())
statusError = false
delete status.plugin_update_available
render()
assert(!update())
console.log('Native cached-update affordance, gap, missing capability, dirty handoff and navigation failure passed')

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
const assertCenteredPreview = () => {
  const play = previewButton()
  const mode = select('streamToggle')
  assert.equal(play.style.height, mode.style.height)
  assert.equal(play.style.boxSizing, 'border-box')
  assert.equal(play.style.display, 'inline-flex')
  assert.equal(play.style.alignItems, 'center')
  assert.equal(play.style.justifyContent, 'center')
  assert.equal(play.style.paddingBlock, 0)
  assert.equal(play.children.style.display, 'flex')
  assert.equal(play.children.style.alignItems, 'center')
}
assertCenteredPreview()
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
assertCenteredPreview()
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
const chipTip = items.find(p => p.label === 'chipTip')
assert(chipTip)
assert.equal(chipTip.children.type, 'button')
assert(chipTip.children.className.includes('h-full'))
assert(chipTip.children.className.includes('rounded-none'))
assert(chipTip.children.className.includes('hover:bg-(--chrome-action-hover)'))
assert(!JSON.stringify(items).includes(status.selection_file))
assert(!JSON.stringify(items).includes(settings.base_url))
console.log('Concise status bar tooltip passed')

// Different or missing runtime marker must be visible even when the API
// contract is compatible, but must not lock settings or supported features.
data['llamacpp-tts-status'].api = 8
status.runtime = {...runtime, revision: '0.3.7'}
render()
assert(label('backendRevisionWarn'))
assert(label('UI 0.3.16 · Backend 0.3.7 · PID 1234'))
assert(!previewButton().disabled)
select('advancedHeading').onClick()
render()
items.find(p => p.type === 'number').onChange({target: {value: '43'}})
render()
assert(!label('applyButton').disabled)
delete status.runtime
render()
assert(label('backendRevisionWarn'))
assert(label('UI 0.3.16 · Backend —'))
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
assert(voiceRows().every(p => p.style.borderBottom && !p.style.borderTop))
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


// Compact main, modal Add voice, preview before import, rights gate, staged Apply
// and dirty-close behavior (including the status-bar entry point).
async function testAddFlow() {
  drafts.length = 0
  const current = data['llamacpp-tts-status']
  current.api = 10
  current.runtime = runtime
  current.settings = settings
  current.router = live
  current.selected = {mode: 'none'}
  const add = () => items.find(p => p.label === 'cloneAdd')
  render()
  assert(add() && !label('cloudHeading') && !label('cloneCreate') && !label('seed'))
  assert(label('previewHeading') && !previewButton().disabled)
  add().onClick()
  render()
  assert(select('cloudHeading')['aria-pressed'] && !select('cloneMethod')['aria-pressed'])
  assert(label('cloudFetch').disabled)
  const id = 'a'.repeat(32)
  items.find(p => p.placeholder === 'cloudIdPlaceholder').onChange(id)
  render()
  label('cloudFetch').onClick()
  assert.equal(applied, id)
  activeMutation.onSuccess({ok: true, voice: {id, title: 'Cloud voice', samples: [
    {audio_available: true, text: ''}, {audio_available: true, text: 'Sample transcript'}
  ]}}, id)
  render()
  assert(label('Sample transcript') && select('listenSample') && label('cloudDownload').disabled)
  select('listenSample').onClick({stopPropagation() {}})
  assert.deepEqual(addSample, ['fish', id])
  items.find(p => p.type === 'checkbox').onChange({target: {checked: true}})
  render()
  label('cloudDownload').onClick()
  assert.equal(JSON.stringify(applied), JSON.stringify({id, rightsAcknowledged:true}))
  await activeMutation.mutationFn(applied)
  assert.equal(lastRpc.url, '/cloud_import')
  assert.equal(lastRpc.options.body.select, false)
  assert.equal(lastRpc.options.body.rights_acknowledged, true)
  activeMutation.onSuccess({ok: true, already_exists: true, voice: {id, title: 'Cloud voice', selectable: false}}, applied)
  render()
  assert(label('cloudDownload') && label('applyButton').disabled)
  label('cloudDownload').onClick()
  activeMutation.onSuccess({ok: true, already_exists: true, voice: {id, title: 'Cloud voice', selectable: true}}, applied)
  render()
  assert(!label('cloudDownload') && !label('applyButton').disabled)
  assert.equal(current.selected.mode, 'none')
  label('applyButton').onClick()
  assert.equal(applied.voice, id)
  // The main dialog and chip both request a discard confirmation, not unmounting silently.
  const beforeClose = closeCount
  label('close').onClick()
  render()
  assert(label('discardPrompt') && closeCount === beforeClose)
  label('keepEditing').onClick()
  render()
  assert(!label('discardPrompt') && !label('applyButton').disabled)
  $dialogOpen.set(true)
  items = []; const openChip = Chip()
  assert.equal(openChip.children[0].label, 'chipTip')
  assert.equal(openChip.children[0].children.type, 'button')
  assert.equal(typeof openChip.children[1].onClose, 'function')
  openChip.children[0].children.onClick()
  render()
  assert(label('discardPrompt') && closeCount === beforeClose)
  label('discardChanges').onClick()
  assert.equal(closeCount, beforeClose + 1)
  $dialogOpen.set(false)

  // A public voice with no remote sample can still be restored from its local pair.
  drafts.length = 0
  render()
  add().onClick()
  render()
  items.find(p => p.placeholder === 'cloudIdPlaceholder').onChange(id)
  render()
  label('cloudFetch').onClick()
  activeMutation.onSuccess({ok: true, voice: {id, title: 'Local reference', samples: [], local_reference_available: true}}, id)
  render()
  assert(label('cloudLocalAvailable') && label('cloudDownload').disabled)
  items.find(p => p.type === 'checkbox').onChange({target: {checked: true}})
  render()
  assert(!label('cloudDownload').disabled)
  label('cloudDownload').onClick()
  activeMutation.onSuccess({ok: true, repaired: true, voice: {id, title: 'Local reference', selectable: true}}, applied)
  render()
  assert(!label('cloudDownload') && !label('applyButton').disabled)
  label('applyButton').onClick()
  assert.equal(applied.voice, id)

  // Clone keeps input local until audition or explicit create. The choice is remembered.
  drafts.length = 0
  render()
  add().onClick()
  render()
  select('cloneMethod').onClick()
  render()
  assert(label('cloneCreate').disabled && select('listenSample').disabled)
  const file = {name:'reference.wav', size: 2, arrayBuffer: async () => Uint8Array.from([0,1]).buffer}
  items.find(p => p.type === 'file').onChange({target: {files:[file]}})
  items.find(p=>p.placeholder === 'cloneTitlePlaceholder').onChange('Clone')
  items.find(p=>p.placeholder === 'cloneTranscriptPlaceholder').onChange({target:{value:'Hello'}})
  render()
  assert(!select('listenSample').disabled)
  select('listenSample').onClick({stopPropagation() {}})
  assert.deepEqual(addSample, ['local', 'reference.wav'])
  $playTarget.set({source:'clone-sample', voiceId:'reference.wav'})
  render()
  assert(label('cloneCreate').disabled)
  stoppedPlayback = false
  select('cloudHeading').onClick()
  assert(stoppedPlayback)
  $playTarget.set(null)
  render()
  select('cloneMethod').onClick()
  render()
  assert(!label('cloneCreate').disabled)
  label('cloneCreate').onClick()
  await activeMutation.mutationFn()
  assert.equal(lastRpc.url, '/clone')
  assert.equal(lastRpc.options.body.select, false)
  assert.equal(lastRpc.options.body.audio_b64, 'AAE=')
  activeMutation.onSuccess({ok:true, duration_s:1, voice:{id:'clone',title:'Clone'}})
  render()
  assert(!label('cloneCreate') && !label('applyButton').disabled)
  label('applyButton').onClick()
  assert.equal(applied.voice, 'clone')
  assert.equal(current.selected.mode, 'none')
  drafts.length = 0
  render()
  add().onClick()
  render()
  assert(select('cloneMethod')['aria-pressed'])
  // Old backends retain create/import but cannot call the new audition endpoints.
  current.api = 9
  items.find(p => p.type === 'file').onChange({target:{files:[file]}})
  render()
  assert(select('listenSample').disabled)
  console.log('Compact dialog, modal add, sample preview, rights gate, stage-on-add, remembered method and dirty close passed')
}
testAddFlow().catch(err => { console.error(err); process.exitCode = 1 })
