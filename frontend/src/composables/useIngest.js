import { ref } from 'vue'
import { CONNECTION_LOST, RequestError, postEvents } from '../lib/sse.js'

/** State and actions for analyzing a repo. */
export function useIngest() {
  const isRunning = ref(false)
  // One entry per stage, in the order the server reports them.
  const steps = ref([])
  const error = ref('')
  const canRetry = ref(true) // false if the same URL would only fail again
  // The last repo that finished. It stays usable if a later analysis fails.
  const repo = ref(null)
  const lastUrl = ref('')

  async function analyze(url) {
    if (isRunning.value) return // a double-click sends only one request
    isRunning.value = true
    steps.value = []
    error.value = ''
    lastUrl.value = url
    try {
      for await (const { event, data } of postEvents('/chatbot', { repo_url: url })) {
        if (event === 'progress') {
          showProgress(data)
        } else if (event === 'done') {
          repo.value = { ...data, name: repoName(url) }
          return
        } else if (event === 'error') {
          throw RequestError.fromEvent(data)
        }
      }
      throw new RequestError(CONNECTION_LOST) // ended without done or error
    } catch (problem) {
      const failure = problem instanceof RequestError ? problem : new RequestError(CONNECTION_LOST)
      error.value = failure.message
      canRetry.value = failure.canRetry
    } finally {
      isRunning.value = false
    }
  }

  function showProgress(progress) {
    const last = steps.value.at(-1)
    if (last?.stage === progress.stage) Object.assign(last, progress)
    else steps.value.push({ ...progress })
  }

  function retry() {
    return analyze(lastUrl.value)
  }

  return { isRunning, steps, error, canRetry, repo, analyze, retry }
}

/** "https://github.com/owner/name.git/" -> "owner/name" */
function repoName(url) {
  return url
    .trim()
    .replace('https://github.com/', '')
    .replace(/(\.git)?\/?$/, '')
}
