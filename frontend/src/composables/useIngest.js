import { ref } from 'vue'
import { CONNECTION_LOST, RequestError, postEvents } from '../lib/sse.js'

/** State and actions for analyzing a repo. */
export function useIngest() {
  const isRunning = ref(false)
  // One entry per stage, in the order the server reports them.
  const steps = ref([])
  const error = ref('')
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
          throw new RequestError(data.message)
        }
      }
      throw new RequestError(CONNECTION_LOST) // ended without done or error
    } catch (problem) {
      error.value = problem instanceof RequestError ? problem.message : CONNECTION_LOST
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

  return { isRunning, steps, error, repo, analyze, retry }
}

/** "https://github.com/owner/name.git/" -> "owner/name" */
function repoName(url) {
  return url
    .trim()
    .replace('https://github.com/', '')
    .replace(/(\.git)?\/?$/, '')
}
