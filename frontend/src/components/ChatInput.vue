<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  disabled: { type: Boolean, default: false },
  answering: { type: Boolean, default: false },
})
const emit = defineEmits(['send'])

const LIMIT = 4000 // the server's default; it checks again
const text = ref('')
const box = ref(null)
const length = computed(() => [...text.value.trim()].length) // counted like the server
const isTooLong = computed(() => length.value > LIMIT)
const canSend = computed(
  () => !props.disabled && !props.answering && length.value > 0 && !isTooLong.value,
)

function submit() {
  if (!canSend.value) return
  emit('send', text.value.trim())
  text.value = ''
  focus()
}

function onEnter(event) {
  // Enter also confirms a word in some keyboards, such as Japanese ones.
  if (event.shiftKey || event.isComposing) return
  event.preventDefault()
  submit()
}

const focus = () => box.value.focus()
defineExpose({ focus })
</script>

<template>
  <form class="chat-input" @submit.prevent="submit">
    <label for="question">Your question</label>
    <div class="chat-input-row">
      <textarea
        id="question"
        ref="box"
        v-model="text"
        rows="2"
        aria-describedby="question-hint"
        :aria-invalid="isTooLong"
        :disabled="disabled"
        @keydown.enter="onEnter"
      ></textarea>
      <button type="submit" :disabled="!canSend">{{ answering ? 'Answering…' : 'Send' }}</button>
    </div>
    <p id="question-hint" class="hint" :class="{ 'too-long': isTooLong }">
      <template v-if="isTooLong">
        Messages can be at most {{ LIMIT.toLocaleString('en-US') }} characters. This one has
        {{ length.toLocaleString('en-US') }}.
      </template>
      <template v-else>Enter sends. Shift+Enter starts a new line.</template>
    </p>
  </form>
</template>
