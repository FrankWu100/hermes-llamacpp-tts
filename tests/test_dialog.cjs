// Exercise the uncompiled dialog with a small SDK stand-in. No npm install.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const source = fs.readFileSync(require.resolve('../desktop/plugin.js'), 'utf8')
let index, items, applied
const drafts = []
const settings = { base_url: 'http://localhost:9932', model: 'drama3', profile: 'fish', chunk_chars: 200, seed: 42, n_predict: 2048 }
const data = {
  'llamacpp-tts-status': { ok: true, api: 5, settings },
  'llamacpp-tts-voices': { ok: true, voices: [{ id: 'sample', title: 'Sample' }] },
  'llamacpp-tts-models': { ok: true, models: [
    { id: 'drama3', profile: 'fish', audio: true },
    { id: 'generic', profile: 'basic', audio: null },
    { id: 'stt', profile: 'basic', audio: false }
  ] }
}
function jsx(type, props) { items.push(props); return props }
const dialog = vm.runInNewContext(source.slice(source.indexOf('const ID ='), source.indexOf('export default')) + '\nVoiceDialog', {
  jsx, jsxs: jsx, atom: x => x, useValue: x => x, cn: () => '', usePluginI18n: () => x => x,
  useState(value) {
    const id = index++
    if (!(id in drafts)) drafts[id] = value
    return [drafts[id], v => { drafts[id] = v }]
  },
  useRef: () => ({}), useEffect: () => {}, useQuery: q => ({data: data[q.queryKey[0]]}),
  useMutation: () => ({ mutate: p => { applied = p } }),
  Dialog: 1, DialogContent: 2, DialogFooter: 3, DialogHeader: 4, DialogTitle: 5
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
