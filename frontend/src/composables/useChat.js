import { computed, ref, shallowRef, watch } from 'vue'
import { CONNECTION_LOST, RequestError, postEvents } from '../lib/sse.js'

/** State and actions for asking questions about the analyzed repo (a ref). */
export function useChat(repo) {
  // Each entry holds one question: { id, question, answer, sources, state, error,
  // retry } where state is waiting, writing, done or failed. After a failure,
  // retry is now, later (Groq asked us to wait) or never (it would fail again).
  const exchanges = ref([])
  // The answer being received. Aborting it also stops the server's work.
  const current = shallowRef(null)
  const isAnswering = computed(() => current.value !== null)
  let sessionId
  let nextId = 1

  /** The server keeps history per session, so a new id means a clean start. */
  function newChat() {
    current.value?.abort()
    current.value = null
    exchanges.value = []
    sessionId = crypto.randomUUID()
  }

  // A different repo must never see the previous repo's questions.
  watch(() => repo.value?.repo_id, newChat, { immediate: true, flush: 'sync' })

  function send(question) {
    if (isAnswering.value || !repo.value) return // a double-click sends one request
    exchanges.value.push({ id: nextId++, question })
    return receive(exchanges.value.at(-1))
  }

  /** Ask the last question again. The server does not save failed exchanges. */
  function retry() {
    const last = exchanges.value.at(-1)
    if (isAnswering.value || last?.state !== 'failed' || last.retry !== 'now') return
    return receive(last)
  }

  async function receive(exchange) {
    const request = new AbortController()
    current.value = request
    Object.assign(exchange, { answer: '', sources: [], state: 'waiting', error: '' })
    const body = {
      repo_id: repo.value.repo_id,
      session_id: sessionId,
      message: exchange.question,
    }
    try {
      for await (const { event, data } of postEvents('/get', body, request.signal)) {
        if (request.signal.aborted) return
        if (event === 'token') {
          exchange.state = 'writing'
          exchange.answer += data.text
        } else if (event === 'sources') {
          exchange.sources = data
        } else if (event === 'done') {
          exchange.state = 'done'
          return
        } else if (event === 'error') {
          throw RequestError.fromEvent(data)
        }
      }
      throw new RequestError(CONNECTION_LOST) // ended without done or error
    } catch (problem) {
      if (request.signal.aborted) return
      const failure = problem instanceof RequestError ? problem : new RequestError(CONNECTION_LOST)
      exchange.state = 'failed'
      exchange.error = failure.message
      exchange.retry = !failure.canRetry ? 'never' : failure.waitSeconds ? 'later' : 'now'
      if (exchange.retry === 'later') {
        setTimeout(() => (exchange.retry = 'now'), failure.waitSeconds * 1000)
      }
    } finally {
      if (current.value === request) current.value = null
    }
  }

  return { exchanges, isAnswering, send, retry, newChat }
}
