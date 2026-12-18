/**
 * llama.cpp TTS — desktop UI for the llamacpp-tts TTS plugin.
 *
 * Contributes: a statusbar chip that opens a settings DIALOG (API node +
 * model picker, voice catalog with preview, synthesis parameters) and ⌘K
 * commands (quick preview / open settings). No dock pane — the dialog keeps
 * the right column free.
 * Backend: dashboard/plugin_api.py at /api/plugins/llamacpp-tts/.
 *
 * Plain ESM, loaded uncompiled — jsx() calls, no JSX syntax.
 */

import {
  atom,
  cn,
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  haptic,
  host,
  PALETTE_AREA,
  queryClient,
  Tip,
  useMutation,
  usePluginI18n,
  useQuery,
  useValue
} from '@hermes/plugin-sdk'
import { Fragment, jsx, jsxs } from 'react/jsx-runtime'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'

const ID = 'llamacpp-tts'
const FRONTEND_REVISION = '0.3.16'
const statusPath = '/status?frontend_revision=' + encodeURIComponent(FRONTEND_REVISION)

/** Set in register(); components below close over it. */
let CTX = null

const $dialogOpen = atom(false)
let requestDialogClose = null
/** 'idle' | 'loading' | 'synth' | 'playing' — drives preview controls. */
const $phase = atom('idle')
const $playTarget = atom(null) // { source, voiceId } while a local preview is active
const $elapsed = atom(0)

const PREVIEW_POLL_MS = 1200
/** Stream mode polls faster: each poll delivers a small PCM delta that feeds
 *  the gapless player, so latency of the first audible bytes stays low. */
const STREAM_POLL_MS = 350
const PREVIEW_DEADLINE_MS = 240000
/** The bridge cuts an RPC at 30s; guard against one that never settles so
 *  the button can't get stuck in the busy state forever. */
const RPC_TIMEOUT_MS = 35000

/** Functional API gates, separate from loaded-revision diagnostics.
 *  Modern Hermes owns API remounts; older hosts may retain mounted code. */
const BACKEND_API_MIN = 6
const VOICE_EDIT_API_MIN = 7
const VOICE_LIBRARY_API_MIN = 9
const ADD_SAMPLE_API_MIN = 10

// The preview selector and Play/Stop control share a fixed border-box height.
// An inline-flex child inside a normal button otherwise creates a baseline gap.
const PREVIEW_CONTROL_STYLE = { height: 28, minHeight: 28, boxSizing: 'border-box', paddingBlock: 0, lineHeight: '16px' }

// Five equally sized rows, including Default; overflow scrolls within the list.
const VOICE_ROW_HEIGHT = 40
const VOICE_ROW_STYLE = {
  height: VOICE_ROW_HEIGHT, boxSizing: 'border-box',
  borderBottom: '1px solid var(--ui-stroke-secondary)'
}
const VOICE_LIST_STYLE = {
  height: VOICE_ROW_HEIGHT * 5 + 2, boxSizing: 'border-box', flexShrink: 0,
  overflowY: 'auto', scrollbarWidth: 'thin',
  scrollbarColor: 'var(--ui-stroke-secondary, #888) transparent'
}

// Use the host's native plugin manager; the plugin never runs an update itself.
const PLUGIN_SETTINGS_ROUTE = '/capabilities?tab=plugins&plugin=' + encodeURIComponent(ID)
// TEMPORARY: force the native Update affordance for a visual check; remove after approval.
let previewUpdateButton = true
const UPDATE_BUTTON_STYLE = {
  marginRight: 6,
  // Match Hermes warning ink, falling back to its native yellow palette.
  borderColor: 'color-mix(in srgb, var(--ui-status-warning, var(--ui-yellow)) 55%, transparent)',
  color: 'var(--ui-status-warning, var(--ui-yellow))',
  backgroundColor: 'color-mix(in srgb, var(--ui-status-warning, var(--ui-yellow)) 12%, transparent)'
}

const FISH_VOICE_LIBRARY = 'https://fish.audio/app/voice-library/'
const FISH_TERMS = 'https://fish.audio/terms/'

/** Visible scrollbars for plugin scroll boxes: inject a scoped rule once
 *  (idempotent) — the app's generated CSS gives runtime plugin markup no
 *  webkit scrollbar styling, so overflow boxes look unscrollable. */
function ensureScrollCss() {
  try {
    if (typeof document === 'undefined' || document.getElementById('llamacpp-tts-plugin-css')) return
    const s = document.createElement('style')
    s.id = 'llamacpp-tts-plugin-css'
    s.textContent = '.llamacpp-tts-scroll::-webkit-scrollbar{width:8px;height:8px}'
      + '.llamacpp-tts-scroll::-webkit-scrollbar-thumb{background:var(--ui-stroke-secondary,#888);border-radius:4px}'
      + '.llamacpp-tts-scroll::-webkit-scrollbar-track{background:transparent}'
    document.head.appendChild(s)
  } catch (err) { /* cosmetic only */ }
}
ensureScrollCss()

function withTimeout(promise, ms) {
  let timer
  return Promise.race([
    promise,
    new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('rpc timeout')), ms) })
  ]).finally(() => clearTimeout(timer))
}

// ---------------------------------------------------------------- audio

// Each preview owns its audio and async callbacks. An old job may finish
// after Stop; it must never play audio or reset the controls for a newer job.
let currentPreview = null
function beginPreview(source, voiceId) {
  if (currentPreview) return null
  const session = { stopAudio: null }
  currentPreview = session
  $playTarget.set({ source, voiceId })
  $phase.set(source === 'main' || source === 'row' ? 'synth' : 'loading')
  $elapsed.set(0)
  return session
}
function isCurrent(session) { return currentPreview === session }
function endPreview(session) {
  if (!isCurrent(session)) return
  currentPreview = null
  try { session.stopAudio?.() } catch (_) { /* already stopped */ }
  $phase.set('idle')
  $playTarget.set(null)
}
function stopPreview() {
  if (currentPreview) endPreview(currentPreview)
}

function playBase64(b64, session, mime) {
  let url, audio
  let disposed = false
  const dispose = () => {
    if (disposed) return
    disposed = true
    if (audio) {
      audio.removeEventListener('ended', done)
      audio.removeEventListener('error', failed)
      audio.pause()
    }
    if (url) URL.revokeObjectURL(url)
  }
  const done = () => { dispose(); endPreview(session) }
  const failed = () => {
    if (!disposed && isCurrent(session))
      host.notify({ kind: 'error', message: 'audio playback failed (codec or file issue)' })
    done()
  }
  try {
    url = URL.createObjectURL(new Blob([b64ToBytes(b64)], { type: mime || 'audio/wav' }))
    audio = new Audio(url)
    session.stopAudio = dispose
    audio.addEventListener('ended', done)
    audio.addEventListener('error', failed)
    audio.play().catch(failed)
  } catch (err) {
    dispose()
    if (isCurrent(session)) {
      host.notify({ kind: 'error', message: String(err?.message || err) })
      endPreview(session)
    }
  }
}

function b64ToBytes(b64) {
  const bin = atob(b64)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i)
  return out
}

/** Gapless Web Audio player for raw 16-bit LE PCM chunks (stream preview).
 *  A plain <audio> element cannot play raw PCM. Chunks are chained as
 *  AudioBufferSourceNodes with scheduled start times — BUT playback waits for
 *  a ~0.8s PRE-BUFFER first: generation runs only ~1.4x realtime, so
 *  starting on the first arrived chunk (tens of ms of audio) left no cushion
 *  and every late chunk became an audible gap ("choppy playback"). With the
 *  cushion, supply outpaces consumption and scheduling stays continuous.
 *  finish() flushes whatever is pending so short clips still play. */
function createPcmPlayer() {
  const AC = window.AudioContext || window.webkitAudioContext
  if (!AC) throw new Error('Web Audio unavailable')
  const ctx = new AC()
  // Resume inside the user gesture that created us: an AudioContext born
  // after an await may stay suspended, and a suspended context plays
  // silently — "play pressed, no sound".
  if (ctx.state === 'suspended' && ctx.resume) ctx.resume().catch(() => {})
  let nextTime = 0
  let rate = 44100
  let channels = 1
  let started = false
  let closed = false
  let finishTimer
  const stop = () => {
    if (closed) return
    closed = true
    clearTimeout(finishTimer)
    try { ctx.close().catch(() => {}) } catch (_) { /* already closed */ }
  }
  const pending = []
  let pendingSamples = 0
  const toFrames = (bytes) => {
    const n = bytes.byteLength >> 1
    if (n <= 0) return null
    const i16 = new Int16Array(bytes.buffer, bytes.byteOffset, n)
    const frames = channels > 1 ? Math.floor(n / channels) : n
    if (frames <= 0) return null
    const f32 = new Float32Array(frames * channels)
    for (let i = 0; i < frames; i += 1) {
      for (let c = 0; c < channels; c += 1) f32[i * channels + c] = i16[i * channels + c] / 32768
    }
    return { f32, frames }
  }
  const schedule = () => {
    while (pending.length) {
      const { f32, frames } = pending.shift()
      const buf = ctx.createBuffer(channels, frames, rate)
      if (channels === 1) {
        buf.getChannelData(0).set(f32)
      } else {
        for (let c = 0; c < channels; c += 1) {
          const d = buf.getChannelData(c)
          for (let i = 0; i < frames; i += 1) d[i] = f32[i * channels + c]
        }
      }
      const src = ctx.createBufferSource()
      src.buffer = buf
      src.connect(ctx.destination)
      const t = Math.max(ctx.currentTime + 0.02, nextTime)
      src.start(t)
      nextTime = t + buf.duration
      started = true
    }
  }
  return {
    configure(r, ch) { if (r > 0) rate = r; if (ch > 0) channels = ch },
    push(bytes) {
      const conv = toFrames(bytes)
      if (!conv) return
      pending.push(conv)
      pendingSamples += conv.frames
      // Start only once the pre-buffer (~0.8s) is full; once started, keep
      // scheduling so playback never waits on the poller again.
      if (started || pendingSamples >= rate * channels * 0.8) schedule()
    },
    finish(onEnd) {
      schedule()  // flush pending even below the pre-buffer (short clips)
      if (!started) {
        stop()
        if (onEnd) onEnd('no audio')
        return
      }
      const waitMs = Math.max(0, (nextTime - ctx.currentTime) * 1000) + 150
      finishTimer = setTimeout(() => {
        stop()
        if (onEnd) onEnd(null)
      }, waitMs)
    },
    stop
  }
}

/** Start one preview job and poll for WAV or incremental PCM. Stop
 *  cancels local playback/polling, not the server-side synthesis job. */
async function previewVoice(voiceId, text, stream, source = 'main') {
  const session = beginPreview(source, voiceId)
  if (!session) return
  let player
  let handedOff = false
  const canStream = stream && typeof window !== 'undefined'
    && Boolean(window.AudioContext || window.webkitAudioContext)
  const t0 = Date.now()
  try {
    if (canStream) {
      // Create Web Audio synchronously inside the click gesture.
      player = createPcmPlayer()
      session.stopAudio = () => player.stop()
    }
    const body = canStream ? { stream: true } : {}
    if (voiceId) body.voice_id = voiceId
    if (text) body.text = text
    const res = await withTimeout(CTX.rest('/preview', { method: 'POST', body }), RPC_TIMEOUT_MS)
    if (!isCurrent(session)) return
    if (!res?.ok) { host.notify({ kind: 'error', message: res?.message || 'preview failed' }); return }
    let offset = 0
    const deadline = Date.now() + PREVIEW_DEADLINE_MS
    for (;;) {
      await new Promise(r => setTimeout(r, canStream ? STREAM_POLL_MS : PREVIEW_POLL_MS))
      if (!isCurrent(session)) return
      $elapsed.set(Math.floor((Date.now() - t0) / 1000))
      const st = await withTimeout(CTX.rest(`/preview_job?id=${encodeURIComponent(res.job)}${canStream ? '&offset=' + offset : ''}`), RPC_TIMEOUT_MS)
      if (!isCurrent(session)) return
      if (!st?.ok) { host.notify({ kind: 'error', message: st?.message || 'preview failed' }); return }
      if (player && st.format) player.configure(st.format.sample_rate, st.format.channels)
      if (player && st.pcm_b64) {
        player.push(b64ToBytes(st.pcm_b64))
        offset = st.next_offset
        $phase.set('playing')
      }
      if (st.state === 'done') {
        if (st.audio_b64) {
          player?.stop()
          if (st.fallback) host.notify({ kind: 'info', message: 'router does not support streaming — played full WAV' })
          $phase.set('playing')
          playBase64(st.audio_b64, session)
          handedOff = true
        } else if (player) {
          $phase.set('playing')
          player.finish(err => {
            if (!isCurrent(session)) return
            if (err) host.notify({ kind: 'error', message: 'stream produced no audio' })
            endPreview(session)
          })
          handedOff = true
        } else {
          host.notify({ kind: 'error', message: 'preview produced no audio' })
        }
        return
      }
      if (Date.now() > deadline) { host.notify({ kind: 'error', message: 'preview timed out' }); return }
    }
  } catch (err) {
    if (isCurrent(session)) host.notify({ kind: 'error', message: String(err?.message || err) })
  } finally {
    if (!handedOff) endPreview(session)
  }
}

/** Shared lifecycle for reference auditions, never synthesize or persist a voice. */
async function playReference(source, voiceId, request) {
  const session = beginPreview(source, voiceId)
  if (!session) return
  let handedOff = false
  try {
    const res = await withTimeout(request(session), RPC_TIMEOUT_MS)
    if (!isCurrent(session)) return
    if (!res?.ok) { host.notify({ kind: 'error', message: res?.message || 'sample failed' }); return }
    $phase.set('playing')
    playBase64(res.audio_b64, session, res.mime)
    handedOff = true
  } catch (err) {
    if (isCurrent(session)) host.notify({ kind: 'error', message: String(err?.message || err) })
  } finally {
    if (!handedOff) endPreview(session)
  }
}

function playSample(voiceId) {
  return playReference('sample', voiceId, () => CTX.rest('/sample_voice?id=' + encodeURIComponent(voiceId)))
}

function playCloudSample(voiceId) {
  return playReference('cloud-sample', voiceId, () => CTX.rest('/cloud_sample?id=' + encodeURIComponent(voiceId)))
}

async function encodeAudioFile(file) {
  if (!file || !file.size || file.size > 8 * 1024 * 1024) throw new Error('Audio file is missing or exceeds 8MB')
  const bytes = new Uint8Array(await file.arrayBuffer())
  let bin = ''
  for (let i = 0; i < bytes.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000))
  }
  return btoa(bin)
}

function playCloneSample(file) {
  return playReference('clone-sample', file.name, async session => {
    const audio_b64 = await encodeAudioFile(file)
    if (!isCurrent(session)) return null
    return CTX.rest('/clone_sample', { method: 'POST', body: { audio_b64 } })
  })
}

// ---------------------------------------------------------------- small ui bits

function VoiceIcon({ name }) {
  const paths = {
    play: 'M8 5v14l11-7z',
    stop: 'M6 6h12v12H6z',
    waveform: 'M3 10v4M7 6v12M12 3v18M17 6v12M21 10v4',
    refresh: 'M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5M4 13a8 8 0 0 0 14 5l3-3m0 5v-5h-5',
    chevronDown: 'm6 9 6 6 6-6',
    chevronUp: 'm6 15 6-6 6 6',
    copy: 'M9 8h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2V10a2 2 0 0 1 2-2zM15 4H5a2 2 0 0 0-2 2v10',
    settings: 'M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zM19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.88-.34 1.7 1.7 0 0 0-1.03 1.55V21a2 2 0 0 1-4 0v-.08A1.7 1.7 0 0 0 9 19.4a1.7 1.7 0 0 0-1.88.34l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 4.63 15 1.7 1.7 0 0 0 3.08 14H3a2 2 0 0 1 0-4h.08A1.7 1.7 0 0 0 4.6 9a1.7 1.7 0 0 0-.34-1.88l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 9 4.63 1.7 1.7 0 0 0 10 3.08V3a2 2 0 0 1 4 0v.08A1.7 1.7 0 0 0 15 4.6a1.7 1.7 0 0 0 1.88-.34l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.7 1.7 0 0 0 19.4 9a1.7 1.7 0 0 0 1.55 1H21a2 2 0 0 1 0 4h-.08A1.7 1.7 0 0 0 19.4 15z'
  }
  return jsx('svg', {
    width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none',
    stroke: 'currentColor', strokeWidth: 1.75, strokeLinecap: 'round',
    strokeLinejoin: 'round', 'aria-hidden': true, focusable: false,
    style: { display: 'block', flexShrink: 0 },
    children: jsx('path', { d: paths[name] })
  })
}

function VoiceAction({ icon, label, title, disabled, accent, onClick }) {
  return jsx('button', {
    type: 'button', title: title || label, 'aria-label': label,
    disabled: Boolean(disabled),
    className: cn('inline-flex shrink-0 items-center justify-center rounded-md transition-colors',
      'hover:bg-(--chrome-action-hover) disabled:cursor-not-allowed disabled:opacity-50',
      accent ? 'text-(--ui-accent)' : 'text-(--ui-text-secondary)'),
    style: { width: 28, height: 28, padding: 0 },
    onClick: (e) => { e.stopPropagation(); if (!disabled) onClick() },
    children: jsx(VoiceIcon, { name: icon })
  })
}

function reducedMotion() {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

function FavoriteAction({ favorite, label, disabled, onClick }) {
  return jsx('button', {
    type: 'button', title: label, 'aria-label': label, 'aria-pressed': favorite === true,
    disabled: Boolean(disabled),
    className: 'inline-flex shrink-0 items-center justify-center rounded-md hover:bg-(--chrome-action-hover) disabled:opacity-50',
    style: { width: 20, height: 24, padding: 0, color: favorite ? '#D9A441' : 'var(--ui-text-quaternary)' },
    onClick: (e) => {
      e.stopPropagation()
      if (disabled) return
      if (!reducedMotion()) e.currentTarget?.animate?.(
        [{ transform: 'scale(1)' }, { transform: 'scale(1.22)' }, { transform: 'scale(1)' }],
        { duration: 200, easing: 'ease-out' })
      onClick()
    },
    children: jsx('svg', { width: 16, height: 16, viewBox: '0 0 24 24',
      fill: favorite ? 'currentColor' : 'none', stroke: 'currentColor',
      strokeWidth: 1.65, strokeLinejoin: 'round', 'aria-hidden': true,
      children: jsx('path', { d: 'M12 2.5l2.9 5.9 6.5 1-4.7 4.6 1.1 6.5-5.8-3.1-5.8 3.1 1.1-6.5-4.7-4.6 6.5-1z' }) })
  })
}

function SectionTitle({ children }) {
  return jsx('div', {
    className: 'text-[0.6875rem] font-medium uppercase tracking-wide text-(--ui-text-tertiary)',
    children
  })
}

function Button({ onClick, children, disabled, title, kind, label, style }) {
  return jsx('button', {
    type: 'button',
    title: title || null,
    'aria-label': label || undefined,
    disabled: Boolean(disabled),
    onClick,
    className: cn(
      'rounded-md px-2 py-1 text-xs transition-colors',
      'border border-(--ui-stroke-secondary) hover:bg-(--chrome-action-hover)',
      'disabled:cursor-not-allowed disabled:opacity-50',
      kind === 'accent' && 'border-(--ui-accent) text-(--ui-accent)'
    ),
    style: kind === 'danger' ? { ...style, color: 'var(--ui-danger, #b94040)' } : style,
    children
  })
}

function Dot({ ok }) {
  return jsx('span', {
    className: 'inline-block h-2 w-2 shrink-0 rounded-full',
    style: { background: ok ? 'var(--ui-accent)' : 'var(--ui-text-quaternary)' }
  })
}

function TextInput({ value, onChange, placeholder, type, disabled }) {
  return jsx('input', {
    type: type || 'text',
    value,
    placeholder: placeholder || null,
    disabled,
    onChange: (e) => onChange(e.target.value),
    className: 'min-w-0 flex-1 rounded-md border border-(--ui-stroke-secondary) bg-transparent px-2 py-1 text-xs outline-none focus:border-(--ui-accent)'
  })
}

// Fish Audio IDs or official voice page URLs (including localized URLs).
// Only the validated ID ever reaches the backend.
function parseFishVoiceId(value) {
  const trimmed = value.trim()
  if (/^[a-f0-9]{32}$/i.test(trimmed)) return trimmed.toLowerCase()
  try {
    const url = new URL(trimmed)
    if (url.protocol !== 'https:' || !['fish.audio', 'www.fish.audio'].includes(url.hostname)
      || url.username || url.password || url.port) return null
    const match = url.pathname.match(/^\/(?:[a-z]{2}(?:-[a-z]{2})?\/)?m\/([a-f0-9]{32})\/?$/i)
    return match ? match[1].toLowerCase() : null
  } catch { return null }
}

async function openFishLink(url, t) {
  // Current SDK opens the user's default browser; older Desktop builds may
  // lack the OS bridge. In that case copy the URL or display it.
  try {
    if (await CTX.os?.openExternal?.(url)) return
  } catch { /* clipboard fallback */ }
  try {
    if (await CTX.os?.writeClipboard?.(url)) {
      host.notify({ kind: 'info', message: t('linkCopied') })
      return
    }
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(url)
      host.notify({ kind: 'info', message: t('linkCopied') })
      return
    }
  } catch { /* display URL fallback */ }
  host.notify({ kind: 'info', message: url })
}

function FishLink({ url, t, children }) {
  return jsx('button', {
    type: 'button',
    className: 'cursor-pointer border-0 bg-transparent p-0 text-xs text-(--ui-accent) underline',
    title: url,
    onClick: () => openFishLink(url, t),
    children
  })
}

// ---------------------------------------------------------------- settings dialog

const ADD_METHOD_KEY = 'llamacpp-tts:add-method'
let lastAddMethod = 'fish'
function readAddMethod() {
  try {
    const value = window.localStorage.getItem(ADD_METHOD_KEY)
    if (value === 'local' || value === 'fish') lastAddMethod = value
  } catch { /* old host or storage unavailable: session fallback */ }
  return lastAddMethod
}
function rememberAddMethod(method) {
  lastAddMethod = method
  try { window.localStorage.setItem(ADD_METHOD_KEY, method) } catch { /* session fallback */ }
}

async function copyVoiceStorage(roots, t) {
  const text = roots.join('\n')
  if (!text) return
  try {
    if (await CTX.os?.writeClipboard?.(text)) {
      host.notify({ kind: 'info', message: t('storageCopied') })
      return
    }
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      host.notify({ kind: 'info', message: t('storageCopied') })
      return
    }
  } catch { /* copy fallback */ }
  host.notify({ kind: 'info', message: text })
}

function nodeKey(url) {
  return (url || '').trim().replace(/\/+$/, '').replace(/\/v1$/, '')
}

function refreshTtsQueries() {
  queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-status'] })
  queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-voices'] })
  queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-models'] })
}

function openVoiceDialog() {
  refreshTtsQueries()
  $dialogOpen.set(true)
}

function useTtsChangeEvents() {
  useEffect(() => {
    // Hermes' public backend-to-Desktop event bridge. Never trust data in
    // the event: just re-read this window's active profile.
    const off = host.onEvent?.('plugin.llamacpp-tts.settings.changed', refreshTtsQueries)
    return typeof off === 'function' ? off : undefined
  }, [])
}

function VoiceDialog({ onClose }) {
  const t = usePluginI18n(ID)
  const phase = useValue($phase)
  const elapsed = useValue($elapsed)
  const playTarget = useValue($playTarget)
  const isPreviewing = (source, id) => playTarget?.source === source && playTarget.voiceId === id
  const [previewText, setPreviewText] = useState('')
  const [streamOn, setStreamOn] = useState(true)
  const [probeUrl, setProbeUrl] = useState(null)
  const [nodeDraft, setNodeDraft] = useState(null)
  const [paramsDraft, setParamsDraft] = useState(null)
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [confirmClose, setConfirmClose] = useState(null)

  const statusQ = useQuery({
    queryKey: ['llamacpp-tts-status'],
    queryFn: () => CTX.rest(statusPath),
    refetchInterval: 15000, refetchOnMount: "always"
  })
  const status = statusQ.data?.ok ? statusQ.data : null
  const settings = status?.settings
  const updateAvailable = !!status && (previewUpdateButton || status.plugin_update_available === true)
    && !statusQ.isError && typeof host.navigate === 'function'
  const nd = nodeDraft || settings || {}
  const base = nodeKey(nd.base_url)
  const active = base === nodeKey(settings?.base_url)
  const probing = !active && !!base && probeUrl === base
  const modelsQ = useQuery({
    queryKey: ['llamacpp-tts-models', probeUrl],
    queryFn: () => CTX.rest('/models?base_url=' + encodeURIComponent(probeUrl)),
    enabled: probing, retry: false
  })
  // Never combine an edited address with another node's list, even for a frame.
  const discovery = active ? status?.router : probing ? modelsQ.data : null
  const result = discovery?.base_url === base ? discovery : null
  const checking = probing && (modelsQ.isFetching || modelsQ.isPending)
  const online = !!result?.online && !checking && !(active ? statusQ.isError : modelsQ.isError)
  const options = (checking ? [] : result?.models || []).filter(m => m.audio !== false)
    .sort((a, b) => Number(b.status === 'loaded') - Number(a.status === 'loaded'))
  const chosen = options.find(m => m.id === nd.model)
    || options.find(m => m.id === (active ? settings?.model : result?.preferred))
    || (online && options.find(m => m.id === settings?.model))
    || (options.length === 1 || !online ? options[0] : null)
  const ready = online && !!chosen
  const fish = ready && chosen.profile === 'fish'
  // The local reference library is independent of the speech node.
  // Keep the last known Fish library accessible while checking or offline;
  // a known Basic model still omits reference controls.
  const referenceLibrary = ((ready || chosen?.id === nd.model) ? chosen?.profile || settings?.profile : settings?.profile) === 'fish'
  const voicesQ = useQuery({
    queryKey: ['llamacpp-tts-voices'], queryFn: () => CTX.rest('/voices'),
    enabled: referenceLibrary, refetchInterval: 15000, refetchOnMount: "always"
  })
  const voices = voicesQ.data?.ok ? voicesQ.data : { voices: [], selected: {} }
  const sortedVoices = [...voices.voices].sort((a, b) => Number(!!b.favorite) - Number(!!a.favorite))
  const voiceOrder = JSON.stringify(sortedVoices.map(v => v.id))
  const voiceListRef = useRef(null)
  const previousVoicePositions = useRef(null)
  function captureVoicePositions() {
    if (reducedMotion() || !voiceListRef.current) return
    previousVoicePositions.current = new Map(Array.from(
      voiceListRef.current.querySelectorAll('[data-voice-id]'),
      el => [el.dataset.voiceId, el.getBoundingClientRect().top]))
  }
  useLayoutEffect(() => {
    const previous = previousVoicePositions.current
    previousVoicePositions.current = null
    if (!previous || !voiceListRef.current || reducedMotion()) return
    for (const el of voiceListRef.current.querySelectorAll('[data-voice-id]')) {
      if (!previous.has(el.dataset.voiceId)) continue
      const delta = previous.get(el.dataset.voiceId) - el.getBoundingClientRect().top
      if (Math.abs(delta) > 1) el.animate?.(
        [{ transform: 'translateY(' + delta + 'px)' }, { transform: 'translateY(0)' }],
        { duration: 230, easing: 'cubic-bezier(.2,.8,.2,1)' })
    }
  }, [voiceOrder])

  // Staged voice selection: clicking a row only marks it pending (◐); the
  // footer Apply commits it together with the connection + parameter drafts
  // — one save for everything.
  const [pendingVoice, setPendingVoice] = useState(undefined)

  const applyAllM = useMutation({
    // One save for everything: settings patch first, then the staged voice
    // (if any). The payload is passed at call time so drafts can't go stale.
    mutationFn: async (p) => {
      const res = await CTX.rest('/settings', { method: 'POST', body: p.settings })
      if (!res || !res.ok) return res
      if (p.voice) {
        const r2 = await CTX.rest('/selected', { method: 'POST', body: { id: p.voice } })
        if (!r2 || !r2.ok) return r2
        return { ...res, selected: r2.selected }
      }
      return res
    },
    onSuccess: (res) => {
      if (res && res.ok) {
        // Follow active settings again once the save is reflected in the status query.
        const saved = res.settings
        if (saved) queryClient.setQueryData?.(['llamacpp-tts-status'], old =>
          old ? { ...old, settings: saved, ...(res.selected ? {selected: res.selected} : {}) } : old)
        if (res.selected) queryClient.setQueryData?.(['llamacpp-tts-voices'], old =>
          old?.ok ? { ...old, selected: res.selected } : old)
        setNodeDraft(null)
        setParamsDraft(null)
        setProbeUrl(null)
        setPendingVoice(undefined)
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-status'] })
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-voices'] })
        host.notify({ kind: 'info', message: t('applyDone') })
      } else {
        host.notify({ kind: 'error', message: (res && res.message) || 'apply failed' })
      }
    },
    onError: (err) => host.notify({ kind: 'error', message: String((err && err.message) || err) })
  })

  const [voiceEdit, setVoiceEdit] = useState(null)
  const voiceEditM = useMutation({
    mutationFn: (p) => CTX.rest('/voice_metadata', { method: 'POST', body: p }),
    onSuccess: (res) => {
      if (res?.ok) {
        setVoiceEdit(null)
        refreshTtsQueries()
        host.notify({ kind: 'info', message: t('voiceEditSaved') })
      } else {
        host.notify({ kind: 'error', message: res?.message || t('backendError') })
      }
    },
    onError: (err) => host.notify({ kind: 'error', message: String(err?.message || err) })
  })

  const [removeMode, setRemoveMode] = useState(null)
  const favoriteM = useMutation({
    mutationFn: p => CTX.rest('/voice_favorite', { method: 'POST', body: p }),
    onSuccess: (res) => {
      if (res?.ok) {
        const next = voices.voices.map(v => v.id === res.id ? { ...v, favorite: res.favorite } : v)
          .sort((a, b) => Number(!!b.favorite) - Number(!!a.favorite))
        if (JSON.stringify(next.map(v => v.id)) === voiceOrder) previousVoicePositions.current = null
        queryClient.setQueryData?.(['llamacpp-tts-voices'], old => old?.ok ? {
          ...old, voices: old.voices.map(v => v.id === res.id ? { ...v, favorite: res.favorite } : v)
        } : old)
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-voices'] })
      } else {
        previousVoicePositions.current = null
        host.notify({ kind: 'error', message: res?.message || t('backendError') })
      }
    },
    onError: err => {
      previousVoicePositions.current = null
      host.notify({ kind: 'error', message: String(err?.message || err) })
    }
  })
  const removeM = useMutation({
    mutationFn: p => CTX.rest('/voice_remove', { method: 'POST', body: p }),
    onSuccess: (res, request) => {
      if (res?.ok || res?.removed) {
        const id = request.id
        queryClient.setQueryData?.(['llamacpp-tts-voices'], old => old?.ok ? {
          ...old, voices: old.voices.filter(v => v.id !== id),
          count: old.voices.filter(v => v.id !== id).length,
          selected: old.selected?.id === id ? { mode: 'none' } : old.selected
        } : old)
        queryClient.setQueryData?.(['llamacpp-tts-status'], old => old?.selected?.id === id
          ? { ...old, selected: { mode: 'none' } } : old)
        if (pendingVoice === id) setPendingVoice(undefined)
        setRemoveMode(null)
        setVoiceEdit(null)
        refreshTtsQueries()
      }
      host.notify({ kind: res?.ok ? 'info' : 'error', message: res?.ok
        ? t('voiceRemoved') : res?.message || t('backendError') })
    },
    onError: err => host.notify({ kind: 'error', message: String(err?.message || err) })
  })

  const cloneFileRef = useRef(null)
  const [addOpen, setAddOpen] = useState(false)
  const [addMethod, setAddMethod] = useState(readAddMethod())
  const stopAddPreview = () => {
    const target = $playTarget.get?.() || playTarget
    if (target?.source === 'cloud-sample' || target?.source === 'clone-sample') stopPreview()
  }
  const closeAdd = () => {
    stopAddPreview()
    setCloudRights(false)
    setAddOpen(false)
  }
  const changeAddMethod = method => {
    stopAddPreview()
    setAddMethod(method)
    rememberAddMethod(method)
  }
  const [cloneTitle, setCloneTitle] = useState('')
  const [cloneTranscript, setCloneTranscript] = useState('')
  const [cloneDesc, setCloneDesc] = useState('')
  const [cloneFile, setCloneFile] = useState(null)
  const [cloneSelectAfter, setCloneSelectAfter] = useState(true)

  const cloneM = useMutation({
    mutationFn: async () => {
      if (!cloneFile) throw new Error(t('cloneNeedFile'))
      if (cloneFile.size > 8 * 1024 * 1024) throw new Error(t('cloneFileTooLarge'))
      const encoded = await encodeAudioFile(cloneFile)
      return CTX.rest('/clone', {
        method: 'POST',
        body: {
          title: cloneTitle.trim(),
          transcript: cloneTranscript.trim(),
          description: cloneDesc.trim(),
          audio_b64: encoded,
          select: false
        }
      })
    },
    onSuccess: (res) => {
      if (res && res.ok) {
        host.notify({ kind: 'info', message: `${t('cloneDone')}: ${res.voice.title} (${res.duration_s}s)` })
        closeAdd()
        if (cloneSelectAfter && res.voice?.id) setPendingVoice(res.voice.id)
        setCloneTitle(''); setCloneTranscript(''); setCloneDesc(''); setCloneFile(null)
        if (cloneFileRef.current) cloneFileRef.current.value = ''
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-voices'] })
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-status'] })
      } else {
        host.notify({ kind: 'error', message: (res && res.message) || 'clone failed' })
      }
    },
    onError: (err) => host.notify({ kind: 'error', message: String((err && err.message) || err) })
  })

  const [cloudId, setCloudId] = useState('')
  const [cloudInfo, setCloudInfo] = useState(null)
  const [cloudRights, setCloudRights] = useState(false)
  const parsedCloudId = parseFishVoiceId(cloudId)
  // Never show an earlier lookup or reuse its acknowledgement for another ID.
  const cloudResult = cloudInfo?.id === parsedCloudId ? cloudInfo : null
  const cloudSample = (cloudResult?.samples || []).find(s => s.audio_available && String(s.text || '').trim())
  const cloudImportable = !!cloudSample || cloudResult?.local_reference_available === true

  const cloudM = useMutation({
    mutationFn: async (id) => {
      if (!id) throw new Error(t('cloudNeedId'))
      return CTX.rest('/cloud_model?id=' + encodeURIComponent(id))
    },
    onSuccess: (res, id) => {
      if (res && res.ok && res.voice?.id === id) {
        setCloudInfo(res.voice)
      } else {
        setCloudInfo(null)
        host.notify({ kind: 'error', message: (res && res.message) || 'lookup failed' })
      }
    },
    onError: (err) => host.notify({ kind: 'error', message: String((err && err.message) || err) })
  })

  const cloudImportM = useMutation({
    mutationFn: ({ id, rightsAcknowledged }) => {
      if (rightsAcknowledged !== true) throw new Error(t('cloudRightsConfirm'))
      return CTX.rest('/cloud_import', {
        method: 'POST',
        body: { id, select: false, rights_acknowledged: true }
      })
    },
    onSuccess: (res) => {
      if (res && res.ok) {
        if (!res.voice?.id || res.voice.selectable === false) {
          host.notify({ kind: 'error', message: t('cloudIncomplete') })
          return
        }
        host.notify({ kind: 'info', message: `${t(res.repaired ? 'cloudRepair' : res.already_exists ? 'cloudExists' : 'cloudDone')}: ${res.voice.title}` })
        closeAdd()
        setCloudInfo(null)
        setCloudId('')
        setCloudRights(false)
        // Successful imports (including restored or repaired voices) are staged,
        // not activated until Apply.
        setPendingVoice(res.voice.id)
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-voices'] })
        queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-status'] })
      } else {
        host.notify({ kind: 'error', message: (res && res.message) || 'import failed' })
      }
    },
    onError: (err) => host.notify({ kind: 'error', message: String((err && err.message) || err) })
  })

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-voices'] })
    queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-status'] })
    queryClient.invalidateQueries({ queryKey: ['llamacpp-tts-models'] })
  }

  const backendApi = Number((status || {}).api || 0)
  const pd = paramsDraft || settings || {}
  const nodeDirty = !!settings && (!active || ready && chosen.id !== settings.model
    || !!nodeDraft?.model && nodeDraft.model !== settings.model)
  const settingsDirty = !!settings && (nodeDirty || pd.chunk_chars !== settings.chunk_chars
    || (referenceLibrary && (pd.n_predict !== settings.n_predict || pd.seed !== settings.seed)))
  const selected = (active && settings?.profile === 'fish' ? status?.selected : voices.selected) || {}
  const currentVoice = selected.mode === 'voice' ? selected.id : 'none'
  const voiceDirty = referenceLibrary && pendingVoice !== undefined && pendingVoice !== currentVoice
  const dirty = settingsDirty || voiceDirty
  const chooseVoice = id => setPendingVoice(id === currentVoice || id === pendingVoice ? undefined : id)
  const busyAdd = cloneM.isPending || cloudM.isPending || cloudImportM.isPending
  const finishExit = action => {
    if (action === 'update') {
      try {
        host.navigate(PLUGIN_SETTINGS_ROUTE)
      } catch (_) {
        host.notify({ kind: 'error', message: t('pluginUpdateNavigationError') })
        return
      }
    }
    onClose?.()
  }
  const requestExit = action => {
    if ((voiceEdit && voices.voices.some(v => v.id === voiceEdit.id) && backendApi >= VOICE_EDIT_API_MIN) || addOpen || confirmClose || applyAllM.isPending) return
    if (action === 'update' && (!updateAvailable || playTarget)) return
    if (dirty) setConfirmClose(action)
    else finishExit(action)
  }
  const requestClose = () => requestExit('close')
  const requestUpdate = () => requestExit('update')
  useEffect(() => {
    requestDialogClose = requestClose
    return () => { if (requestDialogClose === requestClose) requestDialogClose = null }
  }, [dirty, voiceEdit, voiceOrder, backendApi, addOpen, confirmClose, applyAllM.isPending, onClose])

  if (statusQ.isPending) {
    return jsx(Dialog, {
      open: true,
      onOpenChange: (open) => { if (!open) requestClose() },
      children: jsxs(DialogContent, { children: [
        jsx(DialogHeader, { children: jsx(DialogTitle, { children: t('dialogTitle') }) }),
        jsx('div', { className: 'p-3 text-xs text-(--ui-text-tertiary)', children: t('loading') })
      ] })
    })
  }
  if (!settings) {
    return jsx(Dialog, {
      open: true,
      onOpenChange: (open) => { if (!open) requestClose() },
      children: jsxs(DialogContent, { children: [
        jsx(DialogHeader, { children: jsx(DialogTitle, { children: t('dialogTitle') }) }),
        jsxs('div', { className: 'flex flex-col gap-2 p-3 text-xs', children: [
          jsx('div', { className: 'text-(--ui-text-tertiary)', children: t('backendError') }),
          jsx(Button, { onClick: refresh, children: t('refresh') })
        ] })
      ] })
    })
  }

  // API contract gates features; a different loaded revision is diagnostic
  // only. Hermes owns hot-remount/restart, not the plugin.
  const backendStale = backendApi < BACKEND_API_MIN
  const backendRevision = status?.runtime?.revision || null
  const revisionMismatch = !!status && !statusQ.isError && backendRevision !== FRONTEND_REVISION
  const runtimeSummary = `UI ${FRONTEND_REVISION} · Backend ${backendRevision || '—'}`
    + (Number.isInteger(status?.runtime?.pid) ? ` · PID ${status.runtime.pid}` : '')
  const cloudBackendStale = backendStale
  const voiceEditStale = backendApi < VOICE_EDIT_API_MIN
  const voiceLibraryStale = backendApi < VOICE_LIBRARY_API_MIN
  const editRow = voiceEdit && voices.voices.find(v => v.id === voiceEdit.id)
  const editPatch = editRow ? Object.fromEntries(['custom_name', 'custom_note'].filter(k => voiceEdit[k].trim() !== voiceEdit.initial[k]).map(k => [k, voiceEdit[k].trim()])) : {}
  const sampleStale = backendApi < ADD_SAMPLE_API_MIN
  const previewVoiceTitle = referenceLibrary ? (pendingVoice === 'none' ? t('defaultVoiceShort')
    : pendingVoice ? voices.voices.find(v => v.id === pendingVoice)?.title || pendingVoice
      : selected.title || t('defaultVoiceShort')) : null
  const unchecked = !active && !probing
  const stateKey = unchecked ? 'unchecked' : checking ? 'checking' : online ? 'statusOnline' : 'statusOffline'
  const hint = unchecked ? 'refreshHint' : checking ? 'checking'
    : !online ? (options.length ? 'cachedHint' : 'offlineHint')
    : !chosen ? (options.length ? 'chooseModel' : 'noModels')
    : nodeDirty ? 'applyFirst' : fish ? null : 'basicHint'

  return jsx(Dialog, {
    open: true,
    onOpenChange: (open) => { if (!open) requestClose() },
    children: jsxs(DialogContent, { style: { maxWidth: 560 }, children: [
      jsx(DialogHeader, { children: jsxs(DialogTitle, { children: [
        jsx('span', { children: t('dialogTitle') }),
        jsx('span', { className: 'ml-2 inline-flex items-center gap-1.5 text-xs font-normal text-(--ui-text-tertiary)', children: [
          jsx(Dot, { ok: online }),
          jsx('span', { children: t(stateKey) })
        ] })
      ] }) }),

      jsxs('div', { className: 'llamacpp-tts-scroll flex flex-col gap-3 p-1 text-sm', style: { maxHeight: '70vh', overflowY: 'auto', scrollbarWidth: 'thin', scrollbarColor: 'var(--ui-stroke-secondary, #888) transparent' }, children: [

        (backendStale || revisionMismatch) ? jsxs('div', {
          className: 'rounded-md border border-(--ui-accent) px-2 py-1.5 text-xs text-(--ui-accent)',
          children: [
            jsx('div', { children: t(backendStale ? 'backendStaleWarn' : 'backendRevisionWarn') }),
            jsx('div', { children: runtimeSummary })
          ]
        }) : null,

        // ---- connection: API node + model — one tidy row (Apply lives in the footer)
        jsxs('div', { className: 'flex flex-col gap-1.5', children: [
          jsx(SectionTitle, { children: t('connectionHeading') }),
          jsxs('div', { className: 'flex items-center gap-1.5', children: [
            jsx('div', { className: 'flex min-w-0', style: { flex: '2 1 0' }, children: jsx(TextInput, {
              value: nd.base_url,
              placeholder: 'http://127.0.0.1:9932',
              disabled: applyAllM.isPending,
              onChange: (v) => {
                setNodeDraft({ base_url: v, model: '' })
                setProbeUrl(null)
              }
            }) }),
            VoiceAction({
              icon: 'refresh', label: t('refresh'), title: t('refreshTip'),
              disabled: !base || checking || (active && statusQ.isFetching) || applyAllM.isPending,
              onClick: () => {
                if (active) statusQ.refetch()
                else if (probing) modelsQ.refetch()
                else setProbeUrl(base)
              }
            }),
            // Native select styled exactly like TextInput: the SDK SelectTrigger
            // carries its own (taller) sizing classes that can't be reliably
            // overridden, so the row controls now share one look/height.
            jsx('select', {
              value: chosen?.id || '',
              disabled: !online || !options.length || applyAllM.isPending,
              'aria-label': t('modelLabel'),
              style: { flex: '3 1 0' },
              onChange: (e) => {
                setNodeDraft({ ...nd, model: e.target.value })
              },
              className: 'min-w-0 flex-1 rounded-md border border-(--ui-stroke-secondary) bg-transparent px-2 py-1 text-xs outline-none focus:border-(--ui-accent)',
              children: [
                ...(!chosen ? [jsx('option', { value: '', disabled: true, children: options.length ? t('chooseModel') : '—' }, 'empty')] : []),
                ...options.map((m) =>
                jsx('option', { value: m.id, children: m.status ? `${m.id} · ${m.status}` : m.id }, m.id))
              ]
            })
          ] }),
          hint && jsx('div', { className: 'text-[0.625rem] text-(--ui-text-quaternary)', children: t(hint) })
        ] }),

        // ---- voices
        jsxs('div', { className: 'flex flex-col gap-3', children: [
          referenceLibrary && jsxs('div', { className: 'flex flex-col gap-1.5', children: [
            jsxs('div', { className: 'flex items-center justify-between gap-2', children: [
              jsx(SectionTitle, { children: t('voicesHeading') }),
              jsx(Button, { label: t('cloneAdd'), disabled: addOpen || !!editRow || applyAllM.isPending,
                onClick: () => setAddOpen(true), children: '＋ ' + t('cloneAdd') })
            ] }),
            !voicesQ.data?.ok && jsx('div', { children: t(voicesQ.isPending ? 'loading' : 'backendError') }),
            jsxs('div', { ref: voiceListRef, className: 'llamacpp-tts-scroll rounded-md border border-(--ui-stroke-secondary)', style: VOICE_LIST_STYLE, children: [
              jsxs('div', {
                style: VOICE_ROW_STYLE,
                className: cn('flex cursor-pointer items-center gap-2 px-2 py-1 text-xs transition-colors',
                  (selected.mode === 'none' || pendingVoice === 'none') ? 'bg-(--chrome-action-hover)' : 'hover:bg-(--chrome-action-hover)',
                  pendingVoice === 'none' && 'ring-1 ring-(--ui-accent) ring-inset'),
                onClick: () => chooseVoice('none'),
                children: [
                  jsx('span', { className: 'w-3 text-center text-(--ui-accent)', children: selected.mode === 'none' ? '●' : (pendingVoice === 'none' ? '◐' : '○') }),
                  !voiceLibraryStale && jsx('span', { 'aria-hidden': true, style: { width: 20, flexShrink: 0 } }),
                  jsxs('div', { className: 'min-w-0 flex-1', children: [
                    jsx('div', { className: 'truncate font-medium', children: t('defaultVoice') }),
                    jsx('div', { className: 'truncate text-[0.625rem] text-(--ui-text-quaternary)', children: t('defaultVoiceDescription') })
                  ] })
                ]
              }),
              ...sortedVoices.map((v, index) => jsxs('div', {
                'data-voice-id': v.id,
                style: index === sortedVoices.length - 1 && sortedVoices.length >= 4
                  ? { ...VOICE_ROW_STYLE, borderBottom: 'none' } : VOICE_ROW_STYLE,
                className: cn('flex cursor-pointer items-center gap-2 px-2 py-1 text-xs transition-colors',
                  (selected.id === v.id || pendingVoice === v.id) ? 'bg-(--chrome-action-hover)' : 'hover:bg-(--chrome-action-hover)',
                  pendingVoice === v.id && 'ring-1 ring-(--ui-accent) ring-inset'),
                onClick: () => chooseVoice(v.id),
                children: [
                  jsx('span', { className: 'w-3 text-center text-(--ui-accent)', children: selected.id === v.id ? '●' : (pendingVoice === v.id ? '◐' : '○') }),
                  !voiceLibraryStale && FavoriteAction({
                    favorite: !!v.favorite, label: t(v.favorite ? 'unfavoriteVoice' : 'favoriteVoice'),
                    disabled: favoriteM.isPending || removeM.isPending || applyAllM.isPending,
                    onClick: () => {
                      captureVoicePositions()
                      favoriteM.mutate({ id: v.id, favorite: !v.favorite })
                    }
                  }),
                  jsxs('div', { className: 'min-w-0 flex-1', children: [
                    jsx('div', { className: 'truncate font-medium', title: v.title, children: v.title || v.id }),
                    jsx('div', { className: 'truncate text-[0.625rem] text-(--ui-text-quaternary)',
                      title: v.description, children: v.description || v.id.slice(0, 16) })
                  ] }),
                  jsxs('div', { className: 'flex shrink-0 items-center gap-0.5', children: [
                    VoiceAction({
                      icon: isPreviewing('row', v.id) ? 'stop' : 'play',
                      label: isPreviewing('row', v.id) ? t('stopPreview') : t('previewTest'),
                      accent: true,
                      disabled: !isPreviewing('row', v.id)
                        && (!ready || nodeDirty || applyAllM.isPending || !!playTarget),
                      onClick: () => isPreviewing('row', v.id)
                        ? stopPreview() : previewVoice(v.id, previewText, streamOn && !backendStale, 'row')
                    }),
                    VoiceAction({
                      icon: isPreviewing('sample', v.id) ? 'stop' : 'waveform',
                      label: isPreviewing('sample', v.id) ? t('stopPreview') : t('previewSample'),
                      title: backendStale ? t('backendStaleTip') : undefined,
                      accent: isPreviewing('sample', v.id),
                      disabled: !isPreviewing('sample', v.id)
                        && (applyAllM.isPending || !!playTarget || backendStale),
                      onClick: () => isPreviewing('sample', v.id)
                        ? stopPreview() : playSample(v.id)
                    }),
                    VoiceAction({
                      icon: 'settings', label: t('voiceEdit'),
                      title: voiceEditStale ? t('backendStaleTip') : undefined,
                      disabled: voiceEditStale || voiceEditM.isPending || !!editRow,
                      onClick: () => {
                        const initial = { custom_name: v.custom_name || '', custom_note: v.custom_note || '' }
                        setRemoveMode(null)
                        setVoiceEdit({ id: v.id, ...initial, initial })
                      }
                    })
                  ] })
                ]
              }, v.id)),
              ...(sortedVoices.length < 4 ? [jsx('div', {
                'aria-hidden': true, 'data-voice-empty': true,
                style: {
                  height: VOICE_ROW_HEIGHT * (4 - sortedVoices.length),
                  background: 'var(--ui-text-primary, currentColor)', opacity: 0.025,
                  pointerEvents: 'none'
                }
              })] : [])
            ] }),
            voiceEditStale && !backendStale ? jsx('div', {
              className: 'text-xs text-(--ui-text-tertiary)', children: t('voiceEditReload')
            }) : null,
          ] }),
          jsxs('div', { className: 'flex flex-col gap-1.5', children: [
            jsxs('div', { className: 'flex items-center justify-between gap-2', children: [
              jsx(SectionTitle, { children: t('previewHeading') }),
              previewVoiceTitle && jsx('span', { className: 'truncate text-xs text-(--ui-text-tertiary)',
                title: previewVoiceTitle, children: previewVoiceTitle })
            ] }),
            jsx('textarea', {
              value: previewText, rows: 2, placeholder: t('previewTextPlaceholder'),
              onChange: e => setPreviewText(e.target.value),
              className: 'min-w-0 w-full resize-none rounded-md border border-(--ui-stroke-secondary) bg-transparent px-2 py-1 text-xs outline-none focus:border-(--ui-accent)'
            }),
            jsxs('div', { className: 'flex items-center justify-end gap-1.5', children: [
              // Small mode option (the user's mental model: "an option to
              // pick"): 串流 = play while generating, WAV = full clip first.
              // This is a SELECTOR, not an action — ▶ Play starts the audio.
              jsx('select', {
                value: (fish && streamOn && !backendStale) ? 'stream' : 'wav',
                title: !fish ? t('basicHint') : backendStale ? t('streamStaleTip') : t('streamTip'),
                disabled: !fish || backendStale || !ready,
                'aria-label': t('streamToggle'),
                style: PREVIEW_CONTROL_STYLE,
                onChange: (e) => setStreamOn(e.target.value === 'stream'),
                className: 'rounded-md border border-(--ui-stroke-secondary) bg-transparent px-1.5 py-1 text-xs outline-none focus:border-(--ui-accent) disabled:cursor-not-allowed disabled:opacity-50',
                children: [
                  jsx('option', { value: 'stream', children: t('streamOptStream') }),
                  jsx('option', { value: 'wav', children: 'WAV' })
                ]
              }),
              jsx(Button, {
                kind: 'accent',
                style: { ...PREVIEW_CONTROL_STYLE, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' },
                label: playTarget ? t('stopPreview') : t('previewButton'),
                title: playTarget ? t('stopPreview') : t('previewButton'),
                disabled: !playTarget && (!ready || nodeDirty || applyAllM.isPending),
                onClick: () => playTarget ? stopPreview()
                  : previewVoice(fish ? pendingVoice ?? null : null, previewText, fish && streamOn && !backendStale),
                children: jsxs('span', {
                  style: { display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 4, whiteSpace: 'nowrap', lineHeight: '16px' },
                  children: [
                    jsx(VoiceIcon, { name: playTarget ? 'stop' : 'play' }),
                    jsx('span', { children: playTarget
                      ? t('stopPreview') + (phase === 'synth' ? ' ' + elapsed + 's' : '')
                      : t('previewButton') })
                  ]
                })
              })
            ] })
          ] })
        ] }),

        // ---- synthesis parameters
        jsxs('div', { className: 'flex flex-col gap-2 border-t border-(--ui-stroke-secondary) pt-2', children: [
          jsxs('button', { type: 'button', 'aria-expanded': advancedOpen, 'aria-label': t('advancedHeading'),
            className: 'flex w-full items-center justify-between gap-2 text-xs text-(--ui-text-secondary)',
            onClick: () => setAdvancedOpen(!advancedOpen),
            children: [jsx('span', { children: t('advancedHeading') }), jsx(VoiceIcon, { name: advancedOpen ? 'chevronUp' : 'chevronDown' })] }),
          advancedOpen && jsxs('div', { className: 'flex flex-col gap-2', children: [
            referenceLibrary && jsxs('div', { className: 'flex items-center justify-between gap-2 text-xs', children: [
              jsx('span', { className: 'shrink-0 text-(--ui-text-tertiary)', children: `n_predict · ${pd.n_predict}` }),
              jsx('input', {
                type: 'range', disabled: !ready || applyAllM.isPending, min: 512, max: 3072, step: 64, value: pd.n_predict,
                style: { accentColor: 'var(--ui-accent)' }, className: 'w-full',
                onChange: (e) => setParamsDraft({ ...pd, n_predict: Number(e.target.value) })
              })
            ] }),
            jsxs('div', { className: 'flex items-center justify-between gap-2 text-xs', children: [
              jsx('span', { className: 'shrink-0 text-(--ui-text-tertiary)', children: `${t('chunkChars')} · ${pd.chunk_chars}` }),
              jsx('input', {
                type: 'range', disabled: !ready || applyAllM.isPending, min: 40, max: 500, step: 10, value: pd.chunk_chars,
                style: { accentColor: 'var(--ui-accent)' }, className: 'w-full',
                onChange: (e) => setParamsDraft({ ...pd, chunk_chars: Number(e.target.value) })
              })
            ] }),
            referenceLibrary && jsxs('div', { className: 'flex items-center justify-between gap-2 text-xs', children: [
              jsx('span', { className: 'shrink-0 text-(--ui-text-tertiary)', children: t('seed') }),
              jsx('input', {
                type: 'number', disabled: !ready || applyAllM.isPending, min: 0, max: 4294967295, value: pd.seed,
                onChange: (e) => setParamsDraft({ ...pd, seed: Number(e.target.value) }),
                className: 'w-28 rounded border border-(--ui-stroke-secondary) bg-transparent px-1.5 py-0.5 text-xs outline-none focus:border-(--ui-accent)'
              })
            ] }),
            referenceLibrary && jsxs('div', { className: 'border-t border-(--ui-stroke-secondary) pt-2 flex flex-col gap-1', children: [
              jsxs('div', { className: 'flex items-center justify-between gap-2', children: [
                jsx(SectionTitle, { children: t('voicesRoots') }),
                VoiceAction({ icon: 'copy', label: t('copyStorage'), disabled: !voices.roots?.length,
                  onClick: () => copyVoiceStorage(voices.roots || [], t) })
              ] }),
              jsx('div', { className: 'break-all text-[0.625rem] text-(--ui-text-tertiary)',
                children: (voices.roots || []).join(' · ') || '—' })
            ] })
          ] })
        ] })
      ] }),

      // Add/Import is a separate host Dialog; the main window never grows.
      addOpen ? jsx(Dialog, {
        open: true,
        onOpenChange: open => { if (!open && !busyAdd) closeAdd() },
        children: jsxs(DialogContent, { style: { maxWidth: 440 }, children: [
          jsx(DialogHeader, { children: jsx(DialogTitle, { children: t('cloneAdd') }) }),
          jsxs('div', { className: 'flex flex-col gap-3', style: { maxHeight: '65vh', overflowY: 'auto' }, children: [
            jsxs('div', { className: 'flex items-center gap-1 rounded-md border border-(--ui-stroke-secondary) p-1', role: 'group', children:
              ['local', 'fish'].map(method => jsx('button', { type: 'button', 'aria-pressed': addMethod === method,
                'aria-label': t(method === 'local' ? 'cloneMethod' : 'cloudHeading'),
                disabled: busyAdd,
                className: cn('min-w-0 flex-1 rounded px-2 py-1 text-xs transition-colors',
                  addMethod === method ? 'bg-(--chrome-action-hover) text-(--ui-accent) font-medium' : 'text-(--ui-text-secondary)'),
                onClick: () => changeAddMethod(method), children: t(method === 'local' ? 'cloneMethod' : 'cloudHeading') }, method))
            }),
            addMethod === 'local' ? jsxs('div', { className: 'flex flex-col gap-2', children: [
              jsxs('div', { className: 'flex items-center gap-1.5', children: [
                jsx('span', { className: 'shrink-0 text-xs text-(--ui-text-tertiary)', children: t('cloneTitle') }),
                jsx(TextInput, { disabled: busyAdd, value: cloneTitle, onChange: setCloneTitle, placeholder: t('cloneTitlePlaceholder') })
              ] }),
              jsxs('div', { className: 'flex items-center gap-1.5', children: [
                jsx('span', { className: 'shrink-0 text-xs text-(--ui-text-tertiary)', children: t('cloneFileLabel') }),
                jsx('input', {
                  type: 'file', accept: 'audio/*,.mp3,.wav,.ogg,.webm,.flac,.m4a', hidden: true,
                  ref: cloneFileRef, disabled: busyAdd,
                  onChange: (e) => { stopAddPreview(); setCloneFile((e.target.files && e.target.files[0]) || null) }
                }),
                jsx(Button, { disabled: busyAdd, onClick: () => { if (cloneFileRef.current) cloneFileRef.current.click() }, children: t('clonePickFile') }),
                jsx('span', {
                  className: 'min-w-0 flex-1 truncate text-[0.625rem] text-(--ui-text-quaternary)',
                  children: cloneFile ? `${cloneFile.name} (${(cloneFile.size / 1024).toFixed(0)} KB)` : t('cloneNoFile')
                }),
                VoiceAction({ icon: isPreviewing('clone-sample', cloneFile?.name) ? 'stop' : 'waveform',
                  label: isPreviewing('clone-sample', cloneFile?.name) ? t('stopPreview') : t('listenSample'),
                  title: sampleStale ? t('backendStaleTip') : undefined,
                  disabled: !isPreviewing('clone-sample', cloneFile?.name) && (sampleStale || !cloneFile || !cloneFile.size || cloneFile.size > 8 * 1024 * 1024 || !!playTarget || busyAdd),
                  onClick: () => isPreviewing('clone-sample', cloneFile?.name) ? stopPreview() : playCloneSample(cloneFile) })
              ] }),
              jsx('textarea', {
                value: cloneTranscript, disabled: busyAdd,
                rows: 2,
                placeholder: t('cloneTranscriptPlaceholder'),
                onChange: (e) => setCloneTranscript(e.target.value),
                className: 'min-w-0 flex-1 resize-none rounded-md border border-(--ui-stroke-secondary) bg-transparent px-2 py-1 text-xs outline-none focus:border-(--ui-accent)'
              }),
              jsx(TextInput, { disabled: busyAdd, value: cloneDesc, onChange: setCloneDesc, placeholder: t('cloneDescPlaceholder') }),
              jsxs('label', { className: 'flex items-center gap-1.5 text-xs text-(--ui-text-tertiary)', children: [
                jsx('input', { type: 'checkbox', checked: cloneSelectAfter, disabled: busyAdd, onChange: (e) => setCloneSelectAfter(e.target.checked) }),
                jsx('span', { children: t('cloneSelectAfter') })
              ] }),
              jsx('div', { className: 'text-[0.625rem] text-(--ui-text-quaternary)', children: t('cloneHint') }),
            ] }) : jsxs('div', { className: 'flex flex-col gap-2', children: [
              jsxs('div', { className: 'flex items-center justify-between gap-2', children: [
                jsx('span', { className: 'text-xs text-(--ui-text-tertiary)', children: t('cloudIdLabel') }),
                jsx(FishLink, { url: FISH_VOICE_LIBRARY, t, children: t('cloudBrowse') + ' ↗' })
              ] }),
              jsxs('div', { className: 'flex items-center gap-1.5', children: [
                jsx(TextInput, {
                  value: cloudId,
                  placeholder: t('cloudIdPlaceholder'),
                  disabled: cloudM.isPending || cloudImportM.isPending,
                  onChange: (v) => { stopAddPreview(); setCloudId(v); setCloudInfo(null); setCloudRights(false) }
                }),
                jsx(Button, {
                  disabled: !parsedCloudId || cloudM.isPending || cloudImportM.isPending,
                  onClick: () => {
                    stopAddPreview()
                    setCloudRights(false)
                    setCloudInfo(null)
                    cloudM.mutate(parsedCloudId)
                  },
                  children: cloudM.isPending ? '…' : t('cloudFetch')
                })
              ] }),
              jsxs('div', { className: 'text-xs text-(--ui-text-tertiary)', children: [
                t('cloudHint'), ' ',
                jsx(FishLink, { url: FISH_TERMS, t, children: t('cloudPolicy') + ' ↗' })
              ] }),
              cloudBackendStale ? jsx('div', {
                className: 'text-xs text-(--ui-text-tertiary)',
                children: t('cloudBackendStale')
              }) : null,
              cloudResult ? jsxs('div', { className: 'flex flex-col gap-2 rounded-md border border-(--ui-stroke-secondary) p-2', children: [
                jsxs('div', { className: 'text-xs font-medium', children: [
                  cloudResult.title,
                  cloudResult.author ? ` — ${cloudResult.author}` : ''
                ] }),
                jsx('div', {
                  className: 'text-[0.625rem] text-(--ui-text-tertiary)',
                  children: `${(cloudResult.samples || []).filter((s) => s.audio_available).length} ${t('cloudSamples')}`
                }),
                cloudSample ? jsxs('div', { className: 'flex items-center gap-2', children: [
                  jsx('div', { className: 'min-w-0 flex-1 line-clamp-2 text-xs text-(--ui-text-tertiary)', children: cloudSample.text }),
                  VoiceAction({ icon: isPreviewing('cloud-sample', cloudResult.id) ? 'stop' : 'waveform',
                    label: isPreviewing('cloud-sample', cloudResult.id) ? t('stopPreview') : t('listenSample'),
                    title: sampleStale ? t('backendStaleTip') : undefined,
                    disabled: !isPreviewing('cloud-sample', cloudResult.id) && (sampleStale || !!playTarget || busyAdd),
                    onClick: () => isPreviewing('cloud-sample', cloudResult.id) ? stopPreview() : playCloudSample(cloudResult.id) })
                ] }) : jsx('div', { className: 'text-xs text-(--ui-text-tertiary)', children: t(cloudImportable ? 'cloudLocalAvailable' : 'noImportableSample') }),
                jsx('div', { className: 'border-t border-(--ui-stroke-secondary) pt-2 text-xs text-(--ui-text-tertiary)', children: t('cloudRightsHint') }),
                jsxs('label', { className: 'flex items-start gap-1.5 text-xs', children: [
                  jsx('input', {
                    type: 'checkbox',
                    className: 'mt-0.5 shrink-0',
                    checked: cloudRights,
                    disabled: cloudBackendStale || cloudImportM.isPending || cloudM.isPending,
                    onChange: (e) => setCloudRights(e.target.checked)
                  }),
                  jsx('span', { children: t('cloudRightsConfirm') })
                ] }),
              ] }) : null
            ] })
          ] }),
          jsx(DialogFooter, { children: jsxs('div', { className: 'flex justify-end gap-1.5', children: [
            jsx(Button, { disabled: busyAdd, onClick: closeAdd, children: t('voiceEditCancel') }),
            addMethod === 'local' ? jsx(Button, { kind: 'accent',
              disabled: busyAdd || !!playTarget || !cloneTitle.trim() || !cloneTranscript.trim() || !cloneFile?.size || cloneFile.size > 8 * 1024 * 1024,
              onClick: () => cloneM.mutate(), children: cloneM.isPending ? '…' : t('cloneCreate') })
              : jsx(Button, { kind: 'accent',
                disabled: cloudBackendStale || busyAdd || !!playTarget || !cloudRights || !cloudImportable,
                onClick: () => {
                  if (!cloudBackendStale && !busyAdd && !playTarget && cloudRights && cloudImportable) {
                    cloudImportM.mutate({ id: cloudResult.id, rightsAcknowledged: cloudRights })
                  }
                }, children: cloudImportM.isPending ? t('cloudDownloading') : t('cloudDownload') })
          ] }) })
        ] })
      }) : null,

      confirmClose ? jsx(Dialog, {
        open: true,
        onOpenChange: open => { if (!open) setConfirmClose(null) },
        children: jsxs(DialogContent, { style: { maxWidth: 380 }, children: [
          jsx(DialogHeader, { children: jsx(DialogTitle, { children: t('unsavedChanges') }) }),
          jsx('div', { className: 'text-xs text-(--ui-text-secondary)', children: t('discardPrompt') }),
          jsx(DialogFooter, { children: jsxs('div', { className: 'flex justify-end gap-1.5', children: [
            jsx(Button, { onClick: () => setConfirmClose(null), children: t('keepEditing') }),
            jsx(Button, { kind: 'danger', onClick: () => { const action = confirmClose; setConfirmClose(null); finishExit(action) }, children: t('discardChanges') })
          ] }) })
        ] })
      }) : null,

      // Editing and confirmation use the host's native modal, not the scrolling form.
      editRow && !voiceEditStale ? jsx(Dialog, {
        open: true,
        onOpenChange: open => {
          if (!open && removeMode === null && !voiceEditM.isPending && !removeM.isPending) setVoiceEdit(null)
        },
        children: jsxs(DialogContent, { style: { maxWidth: 400 }, children: [
          jsx(DialogHeader, { children: jsx(DialogTitle, { children: t('voiceEdit') + ' · ' + editRow.title }) }),
          jsxs('div', { className: 'flex flex-col gap-2 text-xs', children: [
            jsxs('label', { className: 'flex flex-col gap-1 text-xs', children: [
              t('voiceCustomName'),
              jsx('input', {
                value: voiceEdit.custom_name, placeholder: editRow.original_title || editRow.title,
                maxLength: 80, disabled: voiceEditM.isPending,
                onChange: (e) => setVoiceEdit({ ...voiceEdit, custom_name: e.target.value }),
                className: 'min-w-0 rounded-md border border-(--ui-stroke-secondary) bg-transparent px-2 py-1 text-xs outline-none focus:border-(--ui-accent)'
              })
            ] }),
            jsxs('label', { className: 'flex flex-col gap-1 text-xs', children: [
              t('voiceCustomNote'),
              jsx('textarea', {
                value: voiceEdit.custom_note, placeholder: editRow.original_description || '—',
                rows: 3, maxLength: 500, disabled: voiceEditM.isPending,
                onChange: (e) => setVoiceEdit({ ...voiceEdit, custom_note: e.target.value }),
                className: 'min-w-0 resize-y rounded-md border border-(--ui-stroke-secondary) bg-transparent px-2 py-1 text-xs outline-none focus:border-(--ui-accent)'
              })
            ] }),
            jsx('div', { className: 'text-[0.625rem] text-(--ui-text-tertiary)', children: t('voiceEditHint') }),
          ] }),
          jsx(DialogFooter, { children: jsxs('div', { className: 'flex w-full items-center gap-1.5', children: [
            !voiceLibraryStale && jsx(Button, {
              kind: 'danger', disabled: voiceEditM.isPending || removeM.isPending || applyAllM.isPending || !!playTarget,
              onClick: () => setRemoveMode('keep'), children: t('voiceRemove')
            }),
            jsx('div', { className: 'flex-1' }),
            jsx(Button, { disabled: voiceEditM.isPending || removeM.isPending, onClick: () => setVoiceEdit(null), children: t('voiceEditCancel') }),
            jsx(Button, {
              kind: 'accent', disabled: voiceEditM.isPending || removeM.isPending || !Object.keys(editPatch).length,
              onClick: () => voiceEditM.mutate({ id: voiceEdit.id, ...editPatch }),
              children: voiceEditM.isPending ? '…' : t('voiceEditSave')
            })
          ] }) }),
          removeMode !== null && !voiceLibraryStale ? jsx(Dialog, {
            open: true,
            onOpenChange: open => { if (!open && !removeM.isPending) setRemoveMode(null) },
            children: jsxs(DialogContent, { style: { maxWidth: 380 }, children: [
              jsx(DialogHeader, { children: jsx(DialogTitle, { children: t('voiceRemoveConfirm') }) }),
              jsxs('div', { className: 'flex flex-col gap-2 text-xs', children: [
                jsx('div', { className: 'truncate font-medium', title: editRow.title, children: editRow.title }),
                ...['keep', 'files'].map(mode => jsxs('label', {
                  className: 'flex items-start gap-2 rounded-md border border-(--ui-stroke-secondary) p-2',
                  children: [
                    jsx('input', { type: 'radio', name: 'llamacpp-tts-removal', value: mode,
                      checked: removeMode === mode, disabled: removeM.isPending || (mode === 'files' && !editRow.can_delete_files),
                      autoFocus: mode === 'keep', style: { accentColor: 'var(--ui-accent)' },
                      onChange: () => setRemoveMode(mode) }),
                    jsxs('div', { className: 'min-w-0 flex-1', children: [
                      jsx('div', { className: 'font-medium', children: t(mode === 'keep' ? 'voiceRemoveOnly' : 'voiceRemoveFiles') }),
                      jsx('div', { className: 'text-(--ui-text-tertiary)', children: t(mode === 'keep' ? 'voiceRemoveKeepHint'
                        : editRow.can_delete_files ? 'voiceRemoveFilesHint' : 'voiceRemoveProtected') })
                    ] })
                  ]
                }, mode))
              ] }),
              jsx(DialogFooter, { children: jsxs('div', { className: 'flex justify-end gap-1.5', children: [
                jsx(Button, { disabled: removeM.isPending, onClick: () => setRemoveMode(null), children: t('voiceEditCancel') }),
                jsx(Button, { kind: 'danger', disabled: removeM.isPending || (removeMode === 'files' && !editRow.can_delete_files),
                  onClick: () => removeM.mutate({ id: editRow.id, delete_files: removeMode === 'files' }),
                  children: removeM.isPending ? '…' : t(removeMode === 'files' ? 'voiceDeletePermanently' : 'voiceRemove') })
              ] }) })
            ] })
          }) : null
        ] })
      }) : null,

      // One compact footer row: optional native Update · Apply · Close.
      jsx(DialogFooter, { children: jsxs('div', { className: 'flex w-full items-center justify-end', style: { gap: 6 }, children: [
        dirty && jsx('span', { className: 'min-w-0 flex-1 text-xs text-(--ui-text-tertiary)', children: t('unsavedChanges') }),
        updateAvailable && jsx(Button, {
          disabled: !!editRow || addOpen || !!confirmClose || applyAllM.isPending || !!playTarget,
          style: UPDATE_BUTTON_STYLE, title: t('pluginUpdateTip'),
          onClick: requestUpdate, children: t('pluginUpdate')
        }),
        jsx(Button, {
          kind: 'accent',
          disabled: !!editRow || addOpen || confirmClose || !ready || applyAllM.isPending || !(settingsDirty || (fish && voiceDirty)),
          onClick: () => applyAllM.mutate({
            settings: {
              base_url: nd.base_url.trim(), model: chosen.id,
              chunk_chars: pd.chunk_chars,
              ...(fish ? { n_predict: pd.n_predict, seed: pd.seed } : {})
            },
            voice: fish && voiceDirty ? pendingVoice : undefined
          }),
          children: applyAllM.isPending ? '…' : t('applyButton')
        }),
        jsx(Button, { disabled: !!editRow || addOpen || confirmClose || applyAllM.isPending, onClick: requestClose, children: t('close') })
      ] }) })
    ] })
  })
}

// ---------------------------------------------------------------- statusbar chip

function Chip() {
  useTtsChangeEvents()
  const t = usePluginI18n(ID)
  const phase = useValue($phase)
  const open = useValue($dialogOpen)
  const statusQ = useQuery({
    queryKey: ['llamacpp-tts-status'], queryFn: () => CTX.rest(statusPath),
    refetchInterval: open ? false : 30000
  })
  const status = statusQ.data
  const selected = status?.selected
  const available = status?.router?.models?.some(m => m.id === status.settings?.model && m.audio !== false)
  const label = statusQ.isPending ? '…'
    : statusQ.isError || !status?.router?.online ? t('statusOffline')
    : !available ? t('noModel')
    : selected?.mode === 'voice' ? selected.title || selected.id : t('defaultVoiceShort')
  // The native status bar styles its direct child as the interactive chip.
  // Tip is an asChild trigger, so wrapping the button in a span applies the
  // Portal chip's padding to that span and leaves a smaller hover/click area.
  // Keep the dialog as a sibling, not inside the tooltip's trigger.
  return jsxs(Fragment, { children: [
    jsx(Tip, {
      label: t('chipTip'),
      children: jsx('button', {
        className: cn(
          'inline-flex h-full items-center gap-1 rounded-none px-1.5 text-[0.6875rem] transition-colors',
          'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
        ),
        type: 'button',
        onClick: () => { haptic('tap'); if (open) requestDialogClose?.(); else openVoiceDialog() },
        children: phase === 'synth'
          ? jsxs('span', { className: 'inline-flex items-center gap-1', children: [
              jsx('span', { children: '🎙' }),
              jsx('span', { className: 'inline-block animate-spin', children: '⟳' }),
              jsx('span', { children: label })
            ] })
          : `🎙 ${phase === 'playing' ? '♪ ' : ''}${label}`
      })
    }),
    open ? jsx(VoiceDialog, { onClose: () => $dialogOpen.set(false) }) : null
  ] })
}

// ---------------------------------------------------------------- registration

export default {
  id: ID,
  name: 'llama.cpp TTS',
  register(ctx) {
    CTX = ctx
    console.info(`[llamacpp-tts] frontend loaded: revision=${FRONTEND_REVISION}`)
    const t = ctx.i18n
    const zhTW = {
      dialogTitle: '語音設定',
      loading: '載入中…',
      backendError: '後端無法連線 — llamacpp-tts plugin 有啟用嗎?',
      refresh: '重新整理',
      statusOnline: '上線',
      statusOffline: '離線',
      provider: 'Provider',
      connectionHeading: '連線',
      nodeLabel: 'API node',
      refreshTip: '重新連線並取得此節點的模型清單',
      unchecked: '尚未檢查',
      checking: '連線中…',
      refreshHint: '按「重新整理」取得此節點的模型。',
      offlineHint: '無法取得此節點的模型清單，請確認網址並重新整理。',
      cachedHint: '離線中，僅顯示上次取得的模型。連線後才能套用或試聽。',
      chooseModel: '選擇模型',
      noModels: '此節點沒有可選的語音模型。',
      noModel: '模型不可用',
      modelLabel: '模型',
      basicHint: '基本 WAV 合成。此模式不會傳送參考音色或 Fish 專用參數。',
      applyFirst: '套用連線與模型後即可試聽合成語音。',
      voicesHeading: '音色',
      previewHeading: '語音試聽',
      advancedHeading: '進階設定',
      copyStorage: '複製音色儲存位置',
      storageCopied: '已複製儲存位置',
      cloneMethod: '從音檔複製',
      listenSample: '試聽原始樣本',
      noImportableSample: '沒有包含逐字稿的可匯入樣本。',
      unsavedChanges: '尚未套用的變更',
      discardPrompt: '確定要捨棄尚未套用的設定嗎？已新增或管理的音色不受影響。',
      keepEditing: '繼續編輯',
      discardChanges: '捨棄變更',
      voicesRoots: '儲存位置',
      defaultVoice: '預設聲音',
      defaultVoiceDescription: '無參考音檔',
      defaultVoiceShort: '預設',
      preview: '試聽這個聲音',
      previewTest: '合成試聽 — 使用這個音色',
      previewSample: '播放原始參考音檔',
      voiceEdit: '音色設定',
      favoriteVoice: '加入最愛',
      unfavoriteVoice: '取消最愛',
      voiceRemove: '移除',
      voiceRemoveConfirm: '確定要移除音色？',
      voiceRemoveOnly: '僅移除音色',
      voiceRemoveKeepHint: '從清單移除，保留本機音檔與資料。',
      voiceRemoveFiles: '移除音色及檔案',
      voiceRemoveFilesHint: '永久刪除本機參考音檔與音色資料，無法復原。',
      voiceRemoveProtected: '外部、共用或非標準音色資料夾不支援永久刪除。',
      voiceDeletePermanently: '永久刪除',
      voiceRemoved: '音色已移除',
      voiceCustomName: '自訂名稱',
      voiceCustomNote: '自訂備註',
      voiceEditHint: '留空即顯示原始名稱或描述。',
      voiceEditSave: '儲存',
      voiceEditCancel: '取消',
      voiceEditSaved: '音色資料已儲存',
      voiceEditReload: '重新載入插件後即可編輯音色資料。',
      pluginUpdate: '更新',
      pluginUpdateTip: 'Hermes 已確認有更新。前往插件管理。',
      pluginUpdateNavigationError: '無法開啟 Hermes 插件管理。',
      applyButton: '套用',
      applyDone: '已套用',
      backendStaleWarn: '後端 API 過舊 — 重新載入插件，若仍未更新，請重啟 Hermes Gateway 與 Desktop。',
      backendStaleTip: '後端未重載 — 請先把插件 off→on',
      backendRevisionWarn: '前後端版本不同或尚未確認。重新載入插件；若仍顯示此訊息，請重啟 Hermes Gateway 與 Desktop。',
      previewButton: '試聽',
      stopPreview: '停止',
      synthesizing: '合成中',
      playing: '播放中',
      previewTextPlaceholder: '試聽文字(可留空)…',
      chunkChars: '分段字數',
      seed: 'seed',
      save: '套用',
      saved: '設定已套用',
      close: '關閉',
      chipTip: 'llama.cpp TTS — 點擊開啟設定',
      palettePreview: 'llama.cpp TTS:試聽目前聲音',
      paletteSettings: 'llama.cpp TTS:語音設定',
      cloneAdd: '新增聲音',
      cloneTitle: '名稱',
      cloneTitlePlaceholder: '給這個聲音取個名字…',
      cloneFileLabel: '音檔',
      clonePickFile: '選擇…',
      cloneNoFile: '尚未選擇音檔',
      cloneTranscriptPlaceholder: '台詞 — 音檔裡說了什麼(必填,須與內容相符)…',
      cloneDescPlaceholder: '描述(可留空)…',
      cloneSelectAfter: '建立後標記為待選用（仍須套用）',
      cloneHint: '建議 ≤30 秒、清晰人聲;上限 120 秒 / 8MB。',
      cloneCreate: '建立聲音',
      cloneDone: '声音已建立',
      cloneNeedFile: '請先選擇音檔',
      cloneFileTooLarge: '音檔超過 8MB',
      cloudHeading: '從 Fish Audio 匯入',
      cloudBrowse: '瀏覽聲音庫',
      cloudIdLabel: 'Voice ID',
      cloudIdPlaceholder: '聲音 ID 或 Fish Audio 網址…',
      cloudFetch: '查詢',
      cloudNeedId: '請輸入 32 位十六進位聲音 ID 或 Fish Audio 聲音網址',
      cloudSamples: '個可下載樣本',
      cloudDownload: '匯入聲音',
      cloudDownloading: '匯入中…',
      cloudDone: '已匯入聲音',
      cloudExists: '已匯入 — 重用本機音檔',
      cloudRepair: '聲音已修復並匯入',
      cloudLocalAvailable: '可重用本機參考音檔。',
      cloudIncomplete: '本機聲音檔案不完整，尚未匯入。請更新後端後重試。',
      cloudHint: '僅匯入您有權使用的聲音。',
      cloudPolicy: '使用條款',
      cloudRightsHint: '公開試聽樣本不代表允許聲音複製或站外使用。請遵守平台條款及相關法律。',
      cloudRightsConfirm: '我確認已取得必要的權利與許可。',
      cloudBackendStale: '匯入需要新版後端 — 請關閉再開啟插件以重載。',
      linkCopied: '網址已複製 — 請貼到瀏覽器開啟',
      streamToggle: '串流',
      streamTip: '串流試聽:語音邊生成邊播,開聲更快',
      streamStaleTip: '串流需要較新後端 — 插件 off→on 重載',
      streamOptStream: '串流',
    }

    ctx.i18n.register({
      en: {
        dialogTitle: 'Voice settings',
        loading: 'Loading…',
        backendError: 'Backend unreachable — is the llamacpp-tts plugin enabled?',
        refresh: 'Refresh',
        statusOnline: 'online',
        statusOffline: 'offline',
        provider: 'Provider',
        connectionHeading: 'Connection',
        nodeLabel: 'API node',
        refreshTip: 'Reconnect and fetch models from this node',
        unchecked: 'unchecked',
        checking: 'Connecting…',
        refreshHint: 'Click Refresh to fetch models from this node.',
        offlineHint: 'Cannot fetch models. Check the node URL and click Refresh.',
        cachedHint: 'Offline. Showing saved models. Reconnect to apply or preview.',
        chooseModel: 'Select a model',
        noModels: 'No speech models available on this node.',
        noModel: 'No model',
        modelLabel: 'Model',
        basicHint: 'Basic WAV synthesis. Reference audio and Fish settings are omitted.',
        applyFirst: 'Apply the node and model to enable speech previews.',
        voicesHeading: 'Voices',
        previewHeading: 'Voice preview',
        advancedHeading: 'Advanced settings',
        copyStorage: 'Copy voice storage location',
        storageCopied: 'Storage location copied',
        cloneMethod: 'Clone from audio',
        listenSample: 'Listen to sample',
        noImportableSample: 'No importable sample with a transcript.',
        unsavedChanges: 'Unsaved changes',
        discardPrompt: 'Discard unapplied settings? Added voices and library changes are kept.',
        keepEditing: 'Keep editing',
        discardChanges: 'Discard changes',
        voicesRoots: 'Storage',
        defaultVoice: 'Default voice',
        defaultVoiceDescription: 'No reference',
        defaultVoiceShort: 'default',
        preview: 'Preview this voice',
        previewTest: 'Synthesize a preview with this voice',
        previewSample: 'Play original reference audio',
        voiceEdit: 'Voice settings',
        favoriteVoice: 'Add to favorites',
        unfavoriteVoice: 'Remove from favorites',
        voiceRemove: 'Remove',
        voiceRemoveConfirm: 'Remove voice?',
        voiceRemoveOnly: 'Remove voice only',
        voiceRemoveKeepHint: 'Remove from the list and keep local audio and metadata.',
        voiceRemoveFiles: 'Remove voice and local files',
        voiceRemoveFilesHint: 'Permanently delete the local reference audio and voice files. This cannot be undone.',
        voiceRemoveProtected: 'Permanent deletion is unavailable for external, shared or nonstandard voice folders.',
        voiceDeletePermanently: 'Delete permanently',
        voiceRemoved: 'Voice removed',
        voiceCustomName: 'Custom name',
        voiceCustomNote: 'Custom note',
        voiceEditHint: 'Leave blank to use the original name or description.',
        voiceEditSave: 'Save',
        voiceEditCancel: 'Cancel',
        voiceEditSaved: 'Voice details saved',
        voiceEditReload: 'Reload the plugin to edit voice details.',
        pluginUpdate: 'Update',
        pluginUpdateTip: 'Update available in Hermes. Open plugin management.',
        pluginUpdateNavigationError: 'Could not open Hermes plugin management.',
        applyButton: 'Apply',
        applyDone: 'Applied',
        backendStaleWarn: 'Backend API is older. Reload the plugin; if this persists, restart Hermes Gateway and Desktop.',
        backendStaleTip: 'Backend not reloaded — toggle the plugin off→on first',
        backendRevisionWarn: 'Frontend/backend revisions differ or are unconfirmed. Reload the plugin; if this persists, restart Hermes Gateway and Desktop.',
        previewButton: 'Play',
        stopPreview: 'Stop',
        synthesizing: 'Generating',
        playing: 'playing',
        previewTextPlaceholder: 'Preview text (optional)…',
        chunkChars: 'chunk chars',
        seed: 'seed',
        save: 'Apply',
        saved: 'Settings applied',
        close: 'Close',
        chipTip: 'llama.cpp TTS — click for settings',
        palettePreview: 'llama.cpp TTS: Preview current voice',
        paletteSettings: 'llama.cpp TTS: Voice settings',
        cloneAdd: 'Add voice',
        cloneTitle: 'Name',
        cloneTitlePlaceholder: 'Name this voice…',
        cloneFileLabel: 'Audio',
        clonePickFile: 'Pick…',
        cloneNoFile: 'no file selected',
        cloneTranscriptPlaceholder: 'Transcript — what the clip says (required, must match the audio)…',
        cloneDescPlaceholder: 'Description (optional)…',
        cloneSelectAfter: 'Select after adding (Apply to activate)',
        cloneHint: "Prefer ≤30s clean voice; limits 120s / 8MB.",
        cloneCreate: 'Create voice',
        cloneDone: 'Voice created',
        cloneNeedFile: 'Pick an audio file first',
        cloneFileTooLarge: 'Audio file exceeds 8MB',
        cloudHeading: 'Import from Fish Audio',
        cloudBrowse: 'Browse voices',
        cloudIdLabel: 'Voice ID',
        cloudIdPlaceholder: 'Voice ID or Fish Audio URL…',
        cloudFetch: 'Look up',
        cloudNeedId: 'Enter a 32-hex voice ID or a Fish Audio voice URL',
        cloudSamples: 'downloadable samples',
        cloudDownload: 'Import voice',
        cloudDownloading: 'Importing…',
        cloudDone: 'Voice imported',
        cloudExists: 'Voice imported — local files reused',
        cloudRepair: 'Voice repaired and imported',
        cloudLocalAvailable: 'Local reference available for import.',
        cloudIncomplete: 'Existing voice is incomplete and was not imported. Update the backend and try again.',
        cloudHint: 'Only import voices you are authorized to use.',
        cloudPolicy: 'Usage policy',
        cloudRightsHint: 'Public samples do not imply permission for voice cloning or off-platform reuse. Follow platform terms and applicable laws.',
        cloudRightsConfirm: 'I confirm that I have the necessary rights and permissions.',
        cloudBackendStale: 'Import requires the updated backend — toggle the plugin off and on to reload.',
        linkCopied: 'URL copied — paste it into your browser',
        streamToggle: 'Stream',
        streamTip: 'Stream preview: playback starts while still generating',
        streamStaleTip: 'Streaming needs a newer backend — toggle the plugin off→on',
        streamOptStream: 'Stream',
      },
      zh: zhTW,
      'zh-TW': zhTW
    })

    ctx.register({
      id: 'chip',
      area: 'statusBar.right',
      order: 130,
      render: () => jsx(Chip, {})
    })

    ctx.register({
      id: 'palette-preview',
      area: PALETTE_AREA,
      data: {
        id: 'palette-preview',
        label: t.t('palettePreview'),
        keywords: ['llamacpp', 'drama3', 'tts', 'voice', '语音', '试听'],
        run: () => previewVoice(null),
        keepOpen: true
      }
    })

    ctx.register({
      id: 'palette-settings',
      area: PALETTE_AREA,
      data: {
        id: 'palette-settings',
        label: t.t('paletteSettings'),
        keywords: ['llamacpp', 'drama3', 'tts', 'voice', 'setting', '設定', '语音设置', '模型'],
        run: openVoiceDialog
      }
    })
  }
}
