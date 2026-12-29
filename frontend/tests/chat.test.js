import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from '../src/App.vue'
import ChatMessage from '../src/components/ChatMessage.vue'
import { mockLiveFetch, settle } from './helpers.js'

const SOURCES = [
  { path: 'src/app.py', start_line: 3, end_line: 9 },
  { path: 'src/cli.py', start_line: 40, end_line: 40 },
]
let app, fetch, live

beforeEach(async () => {
  ;({ fetch, live } = mockLiveFetch())
  app = mount(App, { attachTo: document.body })
})

afterEach(() => {
  app.unmount()
  vi.unstubAllGlobals()
})

const button = (text) => app.findAll('button').find((b) => b.text().startsWith(text))
const box = () => app.find('#question')
const chat = () => app.find('.chat')
const bodyOf = (call) => JSON.parse(fetch.mock.calls[call][1].body)

/** Every request, ingest or chat, adds one entry to `live`. */
async function startAnalysis(name = 'one') {
  await app.find('#repo-url').setValue(`https://github.com/demo/${name}`)
  await app.find('.repo-form').trigger('submit')
  await settle()
}

async function analyze(name = 'one') {
  await startAnalysis(name)
  live.at(-1).send('done', { repo_id: `id-${name}`, files: 1, chunks: 1, skipped: 0 })
  await settle()
}

async function ask(question) {
  await box().setValue(question)
  await app.find('.chat-input').trigger('submit')
  await settle()
}

async function reply(text, sources = SOURCES) {
  live.at(-1).send('token', { text })
  live.at(-1).send('sources', sources)
  live.at(-1).send('done', {})
  await settle()
}

it('disables chat until indexing finishes', async () => {
  expect(box().element.disabled).toBe(true)
  expect(chat().text()).toContain('Analyze a repository to ask questions about it')
  await startAnalysis()
  expect(box().element.disabled).toBe(true)
  live[0].send('done', { repo_id: 'id-one', files: 1, chunks: 1, skipped: 0 })
  await settle()
  expect(box().element.disabled).toBe(false)
})

it('streams an answer and shows its sources', async () => {
  await analyze()
  await ask('  What does it do?  ')
  expect(fetch.mock.calls[1][0]).toBe('/get')
  expect(bodyOf(1)).toEqual({
    repo_id: 'id-one',
    session_id: expect.stringMatching(/^[\w-]{36}$/),
    message: 'What does it do?',
  })
  expect(app.find('.question').text()).toContain('What does it do?')
  live[1].send('token', { text: 'It **pri' })
  await settle()
  expect(app.find('.markdown').text()).toBe('It **pri')
  live[1].send('token', { text: 'nts**.' })
  await settle()
  expect(app.find('.markdown').html()).toContain('<strong>prints</strong>')
  expect(app.find('.sources').exists()).toBe(false)
  live[1].send('sources', SOURCES)
  live[1].send('done', {})
  await settle()
  const shown = app.findAll('.sources li').map((li) => li.text())
  expect(shown).toEqual(['src/app.py lines 3–9', 'src/cli.py line 40'])
  expect(chat().find('[role=status]').text()).toBe('Answer ready')
})

it('shows the waiting message', async () => {
  await analyze()
  await ask('Why?')
  expect(chat().text()).toContain('This can take up to a minute')
  live[1].send('token', { text: 'Because' })
  await settle()
  expect(chat().text()).not.toContain('This can take up to a minute')
})

it('disables Send while an answer streams but keeps the next draft', async () => {
  await analyze()
  await ask('First')
  await box().setValue('Second')
  expect(button('Answering').element.disabled).toBe(true)
  expect(box().element.disabled).toBe(false)
  await box().trigger('keydown', { key: 'Enter' })
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(box().element.value).toBe('Second')
  await reply('Done')
  expect(button('Send').element.disabled).toBe(false)
})

it('ignores a second submit', async () => {
  await analyze()
  await box().setValue('Once')
  app.find('.chat-input').trigger('submit')
  app.find('.chat-input').trigger('submit')
  await settle()
  expect(fetch).toHaveBeenCalledTimes(2) // the analysis and one question
  expect(app.findAll('.question')).toHaveLength(1)
})

it('does not send an empty message', async () => {
  await analyze()
  expect(button('Send').element.disabled).toBe(true)
  await ask(' \n ')
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('does not send a message over the limit', async () => {
  await analyze()
  await ask('x'.repeat(4001))
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(chat().text()).toContain('Messages can be at most 4,000 characters. This one has 4,001.')
  // An emoji is one character for the server, although JavaScript counts two.
  await box().setValue('😀'.repeat(4000))
  expect(button('Send').element.disabled).toBe(false)
})

it('sends with Enter and adds a line with Shift+Enter', async () => {
  await analyze()
  await box().setValue('Hello')
  await box().trigger('keydown', { key: 'Enter', shiftKey: true })
  await box().trigger('keydown', { key: 'Enter', isComposing: true })
  expect(fetch).toHaveBeenCalledTimes(1)
  await box().trigger('keydown', { key: 'Enter' })
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(box().element.value).toBe('')
})

it('shows an error with a retry that keeps the session', async () => {
  await analyze()
  await ask('Why?')
  live[1].send('token', { text: 'Half an ans' })
  live[1].send('error', { message: 'The answer was interrupted. Try again' })
  await settle()
  expect(app.find('[role=alert]').text()).toContain('The answer was interrupted')
  expect(app.find('.markdown').text()).toBe('Half an ans') // stays visible
  await button('Try again').trigger('click')
  await settle()
  expect(bodyOf(2)).toEqual(bodyOf(1))
  expect(app.find('.markdown').exists()).toBe(false)
  expect(document.activeElement).toBe(box().element)
  await reply('Whole answer')
  expect(app.findAll('.question')).toHaveLength(1)
  expect(app.find('.markdown').text()).toBe('Whole answer')
  expect(app.find('[role=alert]').exists()).toBe(false)
})

it('offers no retry when the same question would fail again', async () => {
  await analyze()
  await ask('Why?')
  live[1].send('error', { message: 'Groq rejected the API key', can_retry: false, wait_seconds: 0 })
  await settle()
  expect(app.find('[role=alert]').text()).toBe('Groq rejected the API key')
  expect(button('Try again')).toBeUndefined()
  await box().setValue('Another question')
  expect(button('Send').element.disabled).toBe(false)
})

it('turns retry on when the wait is over', async () => {
  await analyze()
  await ask('Why?')
  vi.useFakeTimers({ toFake: ['setTimeout'] })
  try {
    const message = "Groq's limit was reached. Try again shortly"
    live[1].send('error', { message, can_retry: true, wait_seconds: 30 })
    await vi.advanceTimersByTimeAsync(29_000)
    expect(button('Try again').element.disabled).toBe(true)
    await button('Try again').trigger('click')
    expect(fetch).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(2_000)
    expect(button('Try again').element.disabled).toBe(false)
  } finally {
    vi.useRealTimers()
  }
  await button('Try again').trigger('click')
  await settle()
  expect(fetch).toHaveBeenCalledTimes(3)
})

it('reports a stream that ends early', async () => {
  await analyze()
  await ask('Why?')
  live[1].send('token', { text: 'Half' })
  live[1].end()
  await settle()
  expect(app.find('[role=alert]').text()).toContain('Connection lost. Try again')
  expect(button('Send')).toBeDefined()
})

it('uses one session until New chat starts another', async () => {
  await analyze()
  await ask('One')
  await reply('1')
  await ask('Two')
  await reply('2')
  expect(bodyOf(2).session_id).toBe(bodyOf(1).session_id)
  await button('New chat').trigger('click')
  expect(app.findAll('.question')).toHaveLength(0)
  expect(document.activeElement).toBe(box().element)
  await ask('Three')
  expect(bodyOf(3).session_id).not.toBe(bodyOf(1).session_id)
})

it('stops the running answer when a new chat starts', async () => {
  await analyze()
  await ask('Old')
  await button('New chat').trigger('click')
  expect(fetch.mock.calls[1][1].signal.aborted).toBe(true)
  await ask('New')
  live[1].send('token', { text: 'late text' })
  live[2].send('token', { text: 'fresh text' })
  await settle()
  expect(app.findAll('.markdown').map((m) => m.text())).toEqual(['fresh text'])
  expect(button('Answering')).toBeDefined() // the old answer did not unlock Send
})

it('clears the chat when the repo changes, but not for the same repo', async () => {
  await analyze('one')
  await ask('About one')
  await reply('1')
  await analyze('one')
  expect(app.findAll('.question')).toHaveLength(1)
  await analyze('two')
  expect(app.findAll('.question')).toHaveLength(0)
  await ask('About two')
  const [first, second] = [bodyOf(1), bodyOf(4)]
  expect(second.repo_id).toBe('id-two')
  expect(second.session_id).not.toBe(first.session_id)
})

const render = (text, sources = []) =>
  mount(ChatMessage, { props: { role: 'assistant', text, sources } })

it('removes malicious HTML', () => {
  const attacks = [
    '<script>alert(1)</script>',
    '<img src=x onerror=alert(1)>',
    '<svg onload=alert(1)>',
    '<iframe src="https://evil.example"></iframe>',
    '[click](javascript:alert(1))',
    '[click](https://evil.example/?q=secret)',
    '![x](https://evil.example/track.png)',
    '![x][ref]\n\n[ref]: https://evil.example/track.png',
    '<https://evil.example>',
    '```"onmouseover="alert(1)\ncode\n```',
    '| a |\n|:-:|\n| <b onclick=alert(1)>x</b> |',
  ]
  for (const attack of attacks) {
    const answer = render(`Before\n\n${attack}\n\nAfter`).find('.markdown')
    expect(answer.text()).toMatch(/^Before[^]*After$/)
    const elements = answer.findAll('*').map((e) => e.element)
    const tags = elements.map((e) => e.localName)
    expect(tags.filter((t) => /script|img|svg|iframe|^a$|^b$/.test(t))).toEqual([])
    expect(elements.flatMap((e) => e.getAttributeNames())).toEqual([])
  }
})

it('still sanitizes if the Markdown step lets HTML through', async () => {
  const { default: MarkdownIt } = await import('markdown-it')
  const spy = vi
    .spyOn(MarkdownIt.prototype, 'render')
    .mockReturnValue('<p style="x">ok<img src=x onerror=alert(1)><script>alert(1)</script></p>')
  const html = render('anything').find('.markdown').element.innerHTML
  spy.mockRestore()
  expect(html).toBe('<p>ok</p>')
})

it('shows questions and source paths as plain text', () => {
  const evil = '<img src=x onerror=alert(1)>'
  const answer = render('ok', [{ path: evil, start_line: 1, end_line: 2 }])
  const question = mount(ChatMessage, { props: { role: 'user', text: `**${evil}**` } })
  expect(answer.find('.path').text()).toBe(evil)
  expect(question.find('p').text()).toBe(`**${evil}**`)
  expect(answer.find('img').exists() || question.find('img').exists()).toBe(false)
})

it('formats code, lists and tables', () => {
  const html = render('3. three\n\n```python\nx < 1\n```\n\n| a |\n|---|\n| b |').html()
  expect(html).toContain('<ol start="3">')
  expect(html).toContain('x &lt; 1')
  expect(html).toContain('<td>b</td>')
})

it('follows the answer and its sources unless the reader scrolled up', async () => {
  // jsdom has no layout, so give the page a height that grows with its content.
  const page = document.documentElement
  const height = () => 1000 + app.findAll('.markdown p, .sources li').length * 200
  Object.defineProperty(page, 'scrollHeight', { configurable: true, get: height })
  Object.defineProperty(page, 'clientHeight', { configurable: true, value: 500 })
  let top = 0
  Object.defineProperty(page, 'scrollTop', {
    configurable: true,
    get: () => top,
    set: (value) => (top = Math.min(value, height() - 500)),
  })
  try {
    await analyze()
    await ask('Long?')
    live[1].send('token', { text: 'One' })
    await settle()
    expect(top).toBe(700)
    live[1].send('sources', SOURCES)
    await settle() // drawn before "done" arrives
    live[1].send('done', {})
    await settle()
    expect(top).toBe(1100)

    await ask('Again?')
    top = 0
    await reply('Two')
    expect(top).toBe(0)
  } finally {
    for (const name of ['scrollHeight', 'clientHeight', 'scrollTop']) delete page[name]
  }
})
