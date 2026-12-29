<script setup>
import { computed, ref } from 'vue'
import ChatInput from './components/ChatInput.vue'
import ChatThread from './components/ChatThread.vue'
import IngestProgress from './components/IngestProgress.vue'
import RepoForm from './components/RepoForm.vue'
import { useChat } from './composables/useChat.js'
import { useIngest } from './composables/useIngest.js'

const { isRunning, steps, error, canRetry, repo, analyze, retry } = useIngest()
const { exchanges, isAnswering, send, retry: retryAnswer, newChat } = useChat(repo)

const chatDisabled = computed(() => !repo.value || isRunning.value)
const input = ref(null)

// The pressed button disappears or turns off, so keyboard focus moves on.
function startNewChat() {
  newChat()
  input.value.focus()
}

function askAgain() {
  retryAnswer()
  input.value.focus()
}
</script>

<template>
  <main class="page">
    <header>
      <h1>Source Code Analyzer</h1>
      <p>Index a public GitHub repository, then ask questions about its Python code.</p>
    </header>
    <RepoForm :busy="isRunning" @analyze="analyze" />
    <IngestProgress
      :steps="steps"
      :busy="isRunning"
      :error="error"
      :can-retry="canRetry"
      :repo="repo"
      @retry="retry"
    />
    <section class="chat" aria-labelledby="chat-title">
      <div class="chat-header">
        <h2 id="chat-title">Chat</h2>
        <button
          type="button"
          class="secondary"
          :disabled="chatDisabled || !exchanges.length"
          @click="startNewChat"
        >
          New chat
        </button>
      </div>
      <p v-if="isRunning" class="hint">You can ask questions when the analysis finishes.</p>
      <p v-else-if="!repo" class="hint">Analyze a repository to ask questions about it.</p>
      <p v-else-if="!exchanges.length" class="hint">
        Ask how something in {{ repo.name }} works. Answers list the files and lines they used.
      </p>
      <ChatThread :exchanges="exchanges" :disabled="chatDisabled" @retry="askAgain" />
      <ChatInput ref="input" :disabled="chatDisabled" :answering="isAnswering" @send="send" />
    </section>
  </main>
</template>
