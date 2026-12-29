<script setup>
import { computed, nextTick, watch } from 'vue'
import ChatMessage from './ChatMessage.vue'

const props = defineProps({
  exchanges: { type: Array, required: true },
  disabled: { type: Boolean, default: false },
})
defineEmits(['retry'])

const NEAR_END = 150 // pixels
const last = computed(() => props.exchanges.at(-1))
const status = computed(
  () => ({ waiting: 'Working on an answer', done: 'Answer ready' })[last.value?.state] ?? '',
)

// Follow the answer as it grows, unless the reader has scrolled up. This runs
// before the page changes, so it measures where the reader was.
watch(
  () => [last.value?.id, last.value?.state, last.value?.answer, last.value?.sources],
  async ([id], [previousId]) => {
    if (!id) return
    const page = document.documentElement
    const isAtEnd = page.scrollHeight - page.scrollTop - page.clientHeight < NEAR_END
    await nextTick()
    if (isAtEnd || id !== previousId) page.scrollTop = page.scrollHeight
  },
)
</script>

<template>
  <div class="thread">
    <article v-for="exchange in exchanges" :key="exchange.id" class="exchange">
      <ChatMessage role="user" :text="exchange.question" />
      <div v-if="exchange.state === 'waiting'" class="waiting">
        <p>Working on an answer. This can take up to a minute.</p>
        <progress aria-label="Working on an answer"></progress>
      </div>
      <ChatMessage
        v-if="exchange.answer"
        role="assistant"
        :text="exchange.answer"
        :sources="exchange.sources"
      />
      <div v-if="exchange.state === 'failed'" class="error" role="alert">
        <p>{{ exchange.error }}</p>
        <button
          v-if="exchange === last && exchange.retry !== 'never'"
          type="button"
          class="secondary"
          :disabled="disabled || exchange.retry === 'later'"
          @click="$emit('retry')"
        >
          Try again
        </button>
      </div>
    </article>
    <!-- Announces the start and end to screen readers, not every word. -->
    <p class="visually-hidden" role="status">{{ status }}</p>
  </div>
</template>
