// Reads server-sent events from a POST request. The browser's own EventSource
// only supports GET, so the stream is read and parsed here.

/** A failure whose message is safe and useful to show to the user. */
export class RequestError extends Error {
  /** canRetry: could the same request work later? waitSeconds: how much later. */
  constructor(message, canRetry = true, waitSeconds = 0) {
    super(message)
    this.canRetry = canRetry
    this.waitSeconds = waitSeconds
  }

  /** From the data of the server's "error" event. */
  static fromEvent(data) {
    return new RequestError(data.message, data.can_retry, data.wait_seconds)
  }
}

export const UNREACHABLE = 'Could not reach the server. Check that it is running, then try again'
export const CONNECTION_LOST = 'Connection lost. Try again'

/** Send JSON and yield each event as { event, data }. */
export async function* postEvents(url, body, signal) {
  let response
  try {
    response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new RequestError(UNREACHABLE)
  }
  if (!response.ok) throw await readFailure(response)

  try {
    yield* parseEvents(response.body)
  } catch (error) {
    if (signal?.aborted) throw error
    throw new RequestError(CONNECTION_LOST)
  }
}

async function readFailure(response) {
  try {
    const { detail } = await response.json()
    // The server refused this request, so the same one would be refused again.
    if (typeof detail === 'string') return new RequestError(detail, false)
  } catch {
    // Not JSON: the development proxy answers like this when FastAPI is off.
  }
  return new RequestError(UNREACHABLE)
}

/**
 * Network chunks can end anywhere: inside an event, a line or even a character.
 * Text is therefore kept until a whole line, and then a whole event, is there.
 */
export async function* parseEvents(stream) {
  const reader = stream.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let event = 'message'
  let data = []
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) return // an unfinished event is dropped, as the standard says
      buffer += decoder.decode(value, { stream: true })

      let end
      while ((end = findLineEnd(buffer))) {
        const line = buffer.slice(0, end.start)
        buffer = buffer.slice(end.next)
        if (line === '') {
          if (data.length) yield { event, data: JSON.parse(data.join('\n')) }
          event = 'message'
          data = []
          continue
        }
        const colon = line.indexOf(':')
        if (colon === 0) continue // a comment, sent to keep the connection open
        const field = colon < 0 ? line : line.slice(0, colon)
        const text = colon < 0 ? '' : line.slice(colon + 1).replace(/^ /, '')
        if (field === 'event') event = text
        if (field === 'data') data.push(text)
      }
    }
  } finally {
    // Stops the server's work if the reader leaves early.
    reader.cancel().catch(() => {})
  }
}

/** Lines may end with \n, \r\n or \r. A final \r may be half of \r\n: wait. */
function findLineEnd(text) {
  const start = text.search(/[\r\n]/)
  if (start < 0) return null
  if (text[start] === '\n') return { start, next: start + 1 }
  if (start === text.length - 1) return null
  return { start, next: start + (text[start + 1] === '\n' ? 2 : 1) }
}
