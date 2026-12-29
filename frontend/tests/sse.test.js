import { afterEach, describe, expect, it, vi } from 'vitest'
import { CONNECTION_LOST, UNREACHABLE, parseEvents, postEvents } from '../src/lib/sse.js'
import { mockFailedFetch, mockLiveFetch, settle, sse, streamOf } from './helpers.js'

afterEach(() => vi.unstubAllGlobals())

async function collect(events) {
  const found = []
  for await (const event of events) found.push(event)
  return found
}

describe('parseEvents', () => {
  const text = sse('progress', { message: 'Größe 日本 😀', current: 1 }) + ': ping\n\n' + sse('done', { a: 'x\ny' })
  const expected = [
    { event: 'progress', data: { message: 'Größe 日本 😀', current: 1 } },
    { event: 'done', data: { a: 'x\ny' } },
  ]

  it('parses events split across chunks', async () => {
    // Every possible place to cut the bytes, including inside a character.
    const bytes = new TextEncoder().encode(text)
    for (let cut = 0; cut <= bytes.length; cut++) {
      const stream = streamOf(bytes.slice(0, cut), bytes.slice(cut))
      expect(await collect(parseEvents(stream))).toEqual(expected)
    }
    const single = streamOf(...Array.from(bytes, (byte) => new Uint8Array([byte])))
    expect(await collect(parseEvents(single))).toEqual(expected)
  })

  it('accepts every kind of line ending, even when split', async () => {
    for (const ending of ['\r\n', '\r']) {
      const bytes = new TextEncoder().encode(text.replaceAll('\n', ending) + 'x')
      const single = streamOf(...Array.from(bytes, (byte) => new Uint8Array([byte])))
      expect(await collect(parseEvents(single))).toEqual(expected)
    }
  })

  it('drops an unfinished event at the end', async () => {
    expect(await collect(parseEvents(streamOf(sse('a', 1), 'event: b\ndata: 2')))).toEqual([
      { event: 'a', data: 1 },
    ])
  })

  it('cancels the stream when the reader stops early', async () => {
    const cancel = vi.fn()
    const stream = new ReadableStream({
      start: (c) => c.enqueue(new TextEncoder().encode(sse('a', 1) + sse('b', 2))),
      cancel,
    })
    for await (const event of parseEvents(stream)) {
      expect(event.event).toBe('a')
      break
    }
    expect(cancel).toHaveBeenCalled()
  })
})

describe('postEvents', () => {
  it('sends JSON', async () => {
    const { fetch, live } = mockLiveFetch()
    const events = collect(postEvents('/chatbot', { repo_url: 'x' }))
    await settle()
    live[0].end()
    await events
    const [url, options] = fetch.mock.calls[0]
    expect(url).toBe('/chatbot')
    expect(options.method).toBe('POST')
    expect(options.headers['Content-Type']).toBe('application/json')
    expect(options.body).toBe('{"repo_url":"x"}')
  })

  it("shows the server's own message for a refused request", async () => {
    mockFailedFetch(422, '{"detail":"Enter a public GitHub URL"}')
    await expect(collect(postEvents('/chatbot', {}))).rejects.toThrow('Enter a public GitHub URL')
  })

  it('explains that the server cannot be reached', async () => {
    mockFailedFetch(500, '')
    await expect(collect(postEvents('/chatbot', {}))).rejects.toThrow(UNREACHABLE)
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    await expect(collect(postEvents('/chatbot', {}))).rejects.toThrow(UNREACHABLE)
  })

  it('reports a connection that breaks midway', async () => {
    const { live } = mockLiveFetch()
    const events = collect(postEvents('/chatbot', {}))
    await settle()
    live[0].send('progress', {})
    live[0].fail()
    await expect(events).rejects.toThrow(CONNECTION_LOST)
  })
})
