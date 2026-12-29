<script setup>
import { computed, ref } from 'vue'

const props = defineProps({ busy: { type: Boolean, default: false } })
const emit = defineEmits(['analyze'])

const url = ref('')
const canSubmit = computed(() => !props.busy && url.value.trim() !== '')

function submit() {
  if (canSubmit.value) emit('analyze', url.value.trim())
}
</script>

<template>
  <form class="repo-form" @submit.prevent="submit">
    <label for="repo-url">GitHub repository</label>
    <div class="repo-form-row">
      <input
        id="repo-url"
        v-model="url"
        type="text"
        inputmode="url"
        autocomplete="off"
        autocapitalize="off"
        spellcheck="false"
        placeholder="https://github.com/owner/repo"
        aria-describedby="repo-notice"
        :disabled="busy"
      />
      <button type="submit" :disabled="!canSubmit">{{ busy ? 'Analyzing…' : 'Analyze' }}</button>
    </div>
    <p id="repo-notice" class="notice">
      Indexing runs on this computer. Your questions, recent chat and the matching code are sent to
      Groq.
    </p>
  </form>
</template>
