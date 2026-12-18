// Exercise the actual local audio lifecycle with deterministic RPCs and timers.
const fs = require('node:fs')
const assert = require('node:assert/strict')
const vm = require('node:vm')
const source = fs.readFileSync(require.resolve('../desktop/plugin.js'), 'utf8')
const atom = value => ({ get: () => value, set: v => { value = v } })
const deferred = () => {
  let resolve
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}
const timers = new Map(), requests = [], clips = [], contexts = [], messages = [], revoked = []
let timerId = 0
const rpc = (url, options) => {
  const d = deferred()
  requests.push({ url, options, ...d })
  return d.promise
}
class Audio {
  constructor(url) { this.url = url; this.events = {}; this.pauses = 0; clips.push(this) }
  addEventListener(name, fn) { this.events[name] = fn }
  removeEventListener(name, fn) { if (this.events[name] === fn) delete this.events[name] }
  play() { return Promise.resolve() }
  pause() { this.pauses++ }
  emit(name) { this.events[name]?.() }
}
class AudioContext {
  constructor() { this.currentTime = 0; this.state = 'running'; this.destination = {}; this.starts = 0; contexts.push(this) }
  createBuffer(channels, frames, rate) {
    return { duration: frames / rate, getChannelData: () => new Float32Array(frames) }
  }
  createBufferSource() { return { connect() {}, start: () => { this.starts++ } } }
  close() { this.state = 'closed'; return Promise.resolve() }
}
const {previewVoice, playSample, playCloudSample, playCloneSample, stopPreview, $playTarget, $phase} = vm.runInNewContext(
  source.slice(source.indexOf('const ID ='), source.indexOf('export default'))
    + '\nCTX = {rest: rpc}; ({previewVoice, playSample, playCloudSample, playCloneSample, stopPreview, $playTarget, $phase})', {
    atom, rpc, Audio, Blob, atob, btoa, window: {AudioContext},
    URL: {createObjectURL: () => 'blob:' + clips.length, revokeObjectURL: url => revoked.push(url)},
    host: {notify: m => messages.push(m)},
    setTimeout: (fn, ms) => { const id = ++timerId; timers.set(id, {fn, ms}); return id },
    clearTimeout: id => timers.delete(id)
  })
const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve() }
const respond = async (value) => { assert(requests.length); requests.shift().resolve(value); await flush() }
const tick = async (ms) => {
  const entry = [...timers.entries()].find(([, t]) => t.ms === ms)
  assert(entry, 'missing timer ' + ms)
  timers.delete(entry[0])
  entry[1].fn()
  await flush()
}
const wave = {ok: true, audio_b64: 'AAE=', mime: 'audio/wav'}
const pcm = Buffer.alloc(44100 * 2).toString('base64')

async function run() {
  const old = playSample('old')
  assert.equal($phase.get(), 'loading')
  stopPreview()
  assert.equal($playTarget.get(), null)
  const next = playSample('new')
  await respond(wave)
  await old
  assert.equal(clips.length, 0)
  assert.equal($playTarget.get().voiceId, 'new')
  await respond(wave)
  await next
  assert.equal(clips.length, 1)
  assert.equal($phase.get(), 'playing')
  assert.equal($playTarget.get().source, 'sample')
  const lateEnded = clips[0].events.ended
  stopPreview()
  assert.equal(clips[0].pauses, 1)
  assert.equal(revoked.length, 1)

  // A stopped preview job's in-flight result and old media end events
  // cannot affect the next clip.
  const wav = previewVoice('wav', 'Hello', false, 'row')
  await respond({ok: true, job: 'wav-job'})
  await tick(1200)
  assert.equal(requests[0].url, '/preview_job?id=wav-job')
  stopPreview()
  const sample = playSample('next')
  lateEnded()
  assert.equal($playTarget.get().voiceId, 'next')
  await respond({...wave, state: 'done'})
  await wav
  assert.equal(clips.length, 1)
  await respond(wave)
  await sample
  assert.equal(clips.length, 2)
  clips[1].emit('ended')
  assert.equal($phase.get(), 'idle')

  // Normal WAV completion.
  const normal = previewVoice('wav', '', false)
  await respond({ok: true, job: 'normal'})
  await tick(1200)
  await respond({...wave, state: 'done'})
  await normal
  assert.equal(clips.length, 3)
  clips[2].emit('ended')
  assert.equal($playTarget.get(), null)

  // Streaming PCM begins playback, then Stop closes AudioContext and
  // an outstanding poll returning late must not schedule more audio.
  const stream = previewVoice('stream', '', true, 'row')
  assert.equal(contexts.length, 1)
  assert.equal(requests[0].options.body.stream, true)
  await respond({ok: true, job: 'stream'})
  await tick(350)
  await respond({ok: true, state: 'running', pcm_b64: pcm, next_offset: 88200})
  assert.equal($phase.get(), 'playing')
  assert.equal(contexts[0].starts, 1)
  await tick(350)
  assert(requests[0].url.includes('offset=88200'))
  stopPreview()
  assert.equal(contexts[0].state, 'closed')
  await respond({ok: true, state: 'done', pcm_b64: pcm})
  await stream
  assert.equal(contexts[0].starts, 1)
  assert.equal($phase.get(), 'idle')

  // Natural stream completion (including pre-buffer flush).
  const short = previewVoice('short', '', true)
  await respond({ok: true, job: 'short'})
  await tick(350)
  await respond({ok: true, state: 'done', pcm_b64: 'AAE=', next_offset: 2})
  await short
  assert.equal(contexts[1].starts, 1)
  const finish = [...timers.values()].find(t => t.ms !== 350 && t.ms !== 35000)
  assert(finish)
  await tick(finish.ms)
  assert.equal(contexts[1].state, 'closed')
  assert.equal($phase.get(), 'idle')

  const fallback = previewVoice('fallback', '', true)
  await respond({ok: true, job: 'fallback'})
  await tick(350)
  await respond({...wave, state: 'done', fallback: true})
  await fallback
  assert.equal(contexts[2].state, 'closed')
  assert.equal(clips.length, 4)
  stopPreview()
  assert.equal(clips[3].pauses, 1)
  assert.equal($playTarget.get(), null)
  // Audition the exact pre-import sample, without a synthesis job or clone.
  const cloud = playCloudSample('a'.repeat(32))
  assert.equal(requests[0].url, '/cloud_sample?id=' + 'a'.repeat(32))
  assert.equal($playTarget.get().source, 'cloud-sample')
  assert.equal($phase.get(), 'loading')
  await respond(wave)
  await cloud
  assert.equal($phase.get(), 'playing')
  stopPreview()
  const local = playCloneSample({name: 'sample.mp3', size: 2,
    arrayBuffer: async () => Uint8Array.from([0, 1]).buffer})
  await flush()
  assert.equal(requests[0].url, '/clone_sample')
  assert.equal(requests[0].options.body.audio_b64, 'AAE=')
  assert.equal($playTarget.get().source, 'clone-sample')
  stopPreview()
  const clipCount = clips.length
  await respond(wave)
  await local
  assert.equal(clips.length, clipCount)
  assert.equal(timers.size, 0)
  assert.equal(messages.filter(m => m.kind === 'error').length, 0)
  console.log('WAV, original reference, stream, fallback, cancellation and late-result isolation passed')
}
run().catch(err => { console.error(err); process.exitCode = 1 })
