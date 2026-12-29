<script>
import DOMPurify from 'dompurify'
import MarkdownIt from 'markdown-it'

// Answers can contain text an attacker placed in the repo. HTML is shown as
// text, and links and images stay as plain Markdown: an image would contact
// another website by itself, and a link could hide where it leads.
const markdown = new MarkdownIt({ html: false, linkify: false })
markdown.disable(['link', 'image', 'autolink', 'reference'])

// The second layer: only the tags that formatting needs, and no attributes
// except the first number of a list.
const ALLOWED = {
  ALLOWED_TAGS: [
    ...['p', 'br', 'hr', 'strong', 'em', 's', 'code', 'pre', 'blockquote'],
    ...['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li'],
    ...['table', 'thead', 'tbody', 'tr', 'th', 'td'],
  ],
  ALLOWED_ATTR: ['start'],
  ALLOW_DATA_ATTR: false,
  ALLOW_ARIA_ATTR: false,
}
</script>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  role: { type: String, required: true }, // "user" or "assistant"
  text: { type: String, required: true },
  sources: { type: Array, default: () => [] },
})

const html = computed(() => DOMPurify.sanitize(markdown.render(props.text), ALLOWED))

const lines = ({ start_line: start, end_line: end }) =>
  start === end ? `line ${start}` : `lines ${start}–${end}`
</script>

<template>
  <div v-if="role === 'user'" class="question">
    <h3 class="visually-hidden">You asked</h3>
    <p>{{ text }}</p>
  </div>
  <div v-else class="answer">
    <h3 class="visually-hidden">Answer</h3>
    <div class="markdown" v-html="html"></div>
    <div v-if="sources.length" class="sources">
      <h4>Sources</h4>
      <ul>
        <li v-for="(source, index) in sources" :key="index">
          <span class="path">{{ source.path }}</span> <span>{{ lines(source) }}</span>
        </li>
      </ul>
    </div>
  </div>
</template>
