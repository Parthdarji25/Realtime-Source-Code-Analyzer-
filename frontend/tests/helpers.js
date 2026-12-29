import { vi } from 'vitest'

const encoder = new TextEncoder()

export const sse = (event, data) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`

export function streamOf(...chunks) {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk)
      }
      controller.close()
    },
  })
}

/** Replaces fetch with a response the test sends piece by piece. */
export function mockLiveFetch() {
  const live = []
  const fetch = vi.fn(async () => {
    let controller
    const body = new ReadableStream({ start: (c) => (controller = c) })
    live.push({
      send: (event, data) => controller.enqueue(encoder.encode(sse(event, data))),
      end: () => controller.close(),
      fail: () => controller.error(new TypeError('network error')),
    })
    return { ok: true, body }
  })
  vi.stubGlobal('fetch', fetch)
  return { fetch, live }
}

export function mockFailedFetch(status, body) {
  const fetch = vi.fn(async () => new Response(body, { status }))
  vi.stubGlobal('fetch', fetch)
  return fetch
}

/** Lets pending stream reads and Vue updates finish. */
export const settle = () => new Promise((resolve) => setTimeout(resolve, 5))
