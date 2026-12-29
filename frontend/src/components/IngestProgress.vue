<script setup>
defineProps({
  steps: { type: Array, required: true },
  busy: { type: Boolean, default: false },
  error: { type: String, default: '' },
  canRetry: { type: Boolean, default: true },
  repo: { type: Object, default: null },
})
defineEmits(['retry'])

const isActive = (index, steps, busy) => busy && index === steps.length - 1
const number = (value) => value.toLocaleString('en-US')
</script>

<template>
  <section v-if="busy || error || repo" class="ingest" aria-label="Analysis">
    <template v-if="busy">
      <ol class="steps">
        <li
          v-for="(step, index) in steps"
          :key="index"
          :class="{ active: isActive(index, steps, busy) }"
        >
          <div class="step-line">
            <span>{{ step.message }}</span>
            <span v-if="step.total > 1" class="count">
              {{ number(step.current) }} of {{ number(step.total) }}
            </span>
          </div>
          <!-- Without a value, the bar shows activity instead of an amount. -->
          <progress
            v-if="isActive(index, steps, busy)"
            :aria-label="step.message"
            :max="step.total > 1 ? step.total : undefined"
            :value="step.total > 1 ? step.current : undefined"
          ></progress>
        </li>
        <li v-if="!steps.length" class="active">
          <div class="step-line"><span>Starting</span></div>
          <progress aria-label="Starting"></progress>
        </li>
      </ol>
      <p class="hint">
        Keep this page open. If you close or refresh it, the analysis stops; analyze the repository
        again to continue.
      </p>
    </template>

    <div v-if="error" class="error" role="alert">
      <p>{{ error }}</p>
      <button v-if="canRetry" type="button" class="secondary" @click="$emit('retry')">
        Try again
      </button>
    </div>

    <dl v-if="repo && !busy" class="summary">
      <div class="summary-name">
        <dt>Repository</dt>
        <dd>{{ repo.name }}</dd>
      </div>
      <div>
        <dt>Files</dt>
        <dd>{{ number(repo.files) }}</dd>
      </div>
      <div>
        <dt>Chunks</dt>
        <dd>{{ number(repo.chunks) }}</dd>
      </div>
      <div>
        <dt>Skipped</dt>
        <dd>{{ number(repo.skipped) }}</dd>
      </div>
    </dl>
    <!-- Announces stages, not every number, to screen readers. -->
    <p class="visually-hidden" role="status">
      {{ busy ? steps.at(-1)?.message : repo && !error ? `${repo.name} is ready` : '' }}
    </p>
  </section>
</template>
