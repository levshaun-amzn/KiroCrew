/**
 * A streaming capture that serves many utterances: the hands-free session's.
 *
 * `start({ endpoint: 'vad' })` asks the server for its model-free end of
 * utterance, and `cut()` ends one utterance and begins the next on the same
 * socket and microphone, so nothing said after the cut is lost.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'

vi.mock('../hooks/mic', () => ({
  acquireMicStream: () => acquire(),
  humanizeMicError: (e: unknown) => String(e),
  createLevelMeter: () => () => {},
  setPreferredMicId: () => {},
  activeDeviceId: (s: { id?: string } | null) => s?.id ?? 'dev-1',
}))

type Track = { stop: ReturnType<typeof vi.fn>; enabled: boolean; readyState: string; label: string; getSettings: () => { deviceId: string } }
const tracks: Track[] = []
const acquireNow = () => Promise.resolve(makeStream())
let acquire: () => Promise<ReturnType<typeof makeStream>> = acquireNow
let noAudioTracks = false
let streamSeq = 0

function makeStream() {
  const id = `dev-${++streamSeq}`
  const track: Track = { stop: vi.fn(), enabled: true, readyState: 'live', label: 'Mock Mic', getSettings: () => ({ deviceId: id }) }
  tracks.push(track)
  return { id, getAudioTracks: () => (noAudioTracks ? [] : [track]), getTracks: () => [track] }
}

const sockets: MockSocket[] = []
const lastSocket = () => sockets[sockets.length - 1]

class MockSocket {
  url: string
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 3
  readyState = 1
  binaryType = ''
  sent: unknown[] = []
  onopen: (() => void) | null = null
  onmessage: ((e: { data: unknown }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(url: string) {
    this.url = url
    sockets.push(this)
    setTimeout(() => this.onopen?.(), 0)
  }
  send(payload: unknown) { this.sent.push(payload) }
  close() {
    if (this.readyState === MockSocket.CLOSED) return
    this.readyState = MockSocket.CLOSED
    const fire = this.onclose
    this.onclose = null
    fire?.()
  }
  frame(msg: Record<string, unknown>) { this.onmessage?.({ data: JSON.stringify(msg) }) }
  /** Audio frames only, each as whether it carries any non-zero byte. */
  audible() {
    return this.sent.filter((p): p is ArrayBuffer => p instanceof ArrayBuffer).map(b => new Uint8Array(b).some(x => x !== 0))
  }
}

const nodes: MockWorkletNode[] = []
const lastNode = () => nodes[nodes.length - 1]

class MockWorkletNode {
  port: { onmessage: ((e: { data: ArrayBuffer }) => void) | null } = { onmessage: null }
  constructor() { nodes.push(this) }
  connect() {}
  disconnect() {}
  /** One frame of non-silent audio, as the worklet would emit for speech. */
  speak(bytes = 640) { this.port.onmessage?.({ data: new Uint8Array(bytes).fill(7).buffer }) }
}

class MockAudioContext {
  audioWorklet = { addModule: () => Promise.resolve() }
  createMediaStreamSource() { return { connect() {}, disconnect() {} } }
  close() { return Promise.resolve() }
}

beforeEach(() => {
  tracks.length = 0
  sockets.length = 0
  nodes.length = 0
  noAudioTracks = false
  acquire = acquireNow
  vi.stubGlobal('WebSocket', MockSocket as unknown as typeof WebSocket)
  vi.stubGlobal('AudioContext', MockAudioContext as unknown as typeof AudioContext)
  vi.stubGlobal('AudioWorkletNode', MockWorkletNode as unknown as typeof AudioWorkletNode)
  Object.defineProperty(navigator, 'mediaDevices', {
    value: { getUserMedia: vi.fn().mockResolvedValue(makeStream()), enumerateDevices: vi.fn().mockResolvedValue([]) },
    configurable: true,
    writable: true,
  })
  // The stub above built a stream of its own; only capture's streams count.
  tracks.length = 0
})

afterEach(() => { vi.unstubAllGlobals() })

async function startReady(opts?: { endpoint?: 'vad' }) {
  const { useStreamingStt } = await import('../hooks/useStreamingStt')
  const onPartial = vi.fn()
  const onFinal = vi.fn()
  const hook = renderHook(() => useStreamingStt({ onPartial, onFinal }))
  await act(async () => { await hook.result.current.start(opts) })
  await waitFor(() => expect(lastNode()).toBeTruthy())
  await act(async () => { lastSocket().frame({ type: 'ready' }) })
  return { hook, onPartial, onFinal }
}

describe('streaming capture: one stream, many utterances', () => {
  it('asks the server for the model-free end of utterance only when told to', async () => {
    const vad = await startReady({ endpoint: 'vad' })
    expect(lastSocket().url).toMatch(/\/api\/ws\/stt\?endpoint=vad$/)
    vad.hook.unmount()
    await startReady()
    expect(lastSocket().url).toMatch(/\/api\/ws\/stt$/)
  })

  it('a cut starts the next utterance with a fresh transcript on the same socket and microphone', async () => {
    const { hook, onPartial } = await startReady({ endpoint: 'vad' })
    const ws = lastSocket()
    await act(async () => { ws.frame({ type: 'final', text: 'Kiro open Notes' }) })
    await act(async () => { ws.frame({ type: 'partial', text: 'and' }) })
    expect(onPartial).toHaveBeenLastCalledWith('Kiro open Notes and', { parts: ['Kiro open Notes', 'and'], finals: 1 })
    act(() => { hook.result.current.cut() })
    await act(async () => { ws.frame({ type: 'partial', text: 'open Mail' }) })
    expect(onPartial).toHaveBeenLastCalledWith('open Mail', { parts: ['open Mail'], finals: 0 })
    expect(sockets).toHaveLength(1)
    expect(ws.readyState).toBe(MockSocket.OPEN)
    expect(tracks[0].stop).not.toHaveBeenCalled()
    expect(hook.result.current.recording).toBe(true)
    // Audio after the cut still goes out on that socket.
    await act(async () => { lastNode().speak() })
    expect(ws.audible().at(-1)).toBe(true)
  })

  it('a cut with no capture running does nothing', async () => {
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn() }))
    act(() => { hook.result.current.cut() })
    expect(sockets).toHaveLength(0)
  })
})

describe('streaming capture: a start its asker no longer wants once the microphone opens', () => {
  async function startPending() {
    let open: () => void = () => {}
    acquire = () => new Promise(resolve => { open = () => resolve(makeStream()) })
    const { useStreamingStt } = await import('../hooks/useStreamingStt')
    const hook = renderHook(() => useStreamingStt({ onPartial: vi.fn(), onFinal: vi.fn() }))
    const ask = { wanted: true }
    let started: Promise<boolean> = Promise.resolve(true)
    act(() => { started = hook.result.current.start({ endpoint: 'vad', wanted: () => ask.wanted }) })
    return { hook, ask, open: () => act(async () => { open(); await Promise.resolve() }), started: () => started }
  }

  it('releases the microphone and opens no socket', async () => {
    const { hook, ask, open, started } = await startPending()
    ask.wanted = false
    await open()
    await expect(started()).resolves.toBe(false)
    expect(tracks).toHaveLength(1)
    expect(tracks[0].stop).toHaveBeenCalled()
    expect(sockets).toHaveLength(0)
    expect(hook.result.current.recording).toBe(false)
  })

  it('opens the socket when it is still wanted', async () => {
    const { open } = await startPending()
    await open()
    await waitFor(() => expect(sockets).toHaveLength(1))
    expect(tracks[0].stop).not.toHaveBeenCalled()
  })
})
