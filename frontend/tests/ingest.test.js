import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from '../src/App.vue'
import { mockFailedFetch, mockLiveFetch, settle } from './helpers.js'

const URL = 'https://github.com/pallets/flask'
const DONE = { repo_id: 'abc', files: 24, chunks: 1300, skipped: 2 }
let app

beforeEach(() => {
  app = mount(App, { attachTo: document.body })
})

afterEach(() => {
  app.unmount()
  vi.unstubAllGlobals()
})

const button = (text) => app.findAll('button').find((b) => b.text().startsWith(text))

async function submit(url = URL) {
  await app.find('#repo-url').setValue(url)
  await app.find('form').trigger('submit')
  await settle()
}

const progress = (stage, message, current, total) => ({ stage, message, current, total })

it('shows the Groq notice before analysis', () => {
  expect(app.text()).toContain(
    'Indexing runs on this computer. Your questions, recent chat and the matching code are sent to Groq.',
  )
})

it('needs a URL before Analyze is enabled', async () => {
  const { fetch } = mockLiveFetch()
  expect(button('Analyze').element.disabled).toBe(true)
  await submit('   ')
  expect(fetch).not.toHaveBeenCalled()
  await app.find('#repo-url').setValue(URL)
  expect(button('Analyze').element.disabled).toBe(false)
})

it('shows live progress for each stage', async () => {
  const { live } = mockLiveFetch()
  await submit()
  expect(app.text()).toContain('Starting')
  live[0].send('progress', progress('clone', 'Cloning the repository', 0, 1))
  await settle()
  expect(app.find('progress').element.hasAttribute('value')).toBe(false) // amount unknown
  live[0].send('progress', progress('embed', 'Indexing code', 16, 1300))
  live[0].send('progress', progress('embed', 'Indexing code', 32, 1300))
  await settle()
  expect(app.findAll('.steps li')).toHaveLength(2)
  expect(app.text()).toContain('32 of 1,300')
  expect(app.findAll('progress')).toHaveLength(1)
  expect(app.find('progress').element.value).toBe(32)
  expect(app.find('progress').element.max).toBe(1300)
})

it('disables the form while running and shows a summary when done', async () => {
  const { live } = mockLiveFetch()
  await submit(`${URL}.git/`)
  expect(app.find('#repo-url').element.disabled).toBe(true)
  expect(button('Analyzing').element.disabled).toBe(true)
  live[0].send('done', DONE)
  await settle()
  expect(app.find('#repo-url').element.disabled).toBe(false)
  expect(app.find('.summary').text()).toMatch(/pallets\/flask.*24.*1,300.*2/)
  expect(app.find('.steps').exists()).toBe(false)
  expect(app.find('[role=status]').text()).toBe('pallets/flask is ready')
})

it('ignores a second submit', async () => {
  const { fetch } = mockLiveFetch()
  await app.find('#repo-url').setValue(URL)
  app.find('form').trigger('submit')
  app.find('form').trigger('submit')
  await settle()
  await app.find('form').trigger('submit')
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('shows an error with a retry that sends the same URL', async () => {
  const { fetch, live } = mockLiveFetch()
  await submit()
  live[0].send('error', { message: 'Cloning failed. Try again', can_retry: true, wait_seconds: 0 })
  await settle()
  expect(app.find('[role=alert]').text()).toContain('Cloning failed')
  await button('Try again').trigger('click')
  await settle()
  expect(app.find('[role=alert]').exists()).toBe(false)
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({ repo_url: URL })
  live[1].send('done', DONE)
  await settle()
  expect(app.find('.summary').exists()).toBe(true)
})

it('shows the message for a refused URL', async () => {
  mockFailedFetch(422, '{"detail":"Enter a public GitHub URL such as https://github.com/owner/repo"}')
  await submit('nonsense')
  expect(app.find('[role=alert]').text()).toContain('Enter a public GitHub URL')
  expect(button('Try again')).toBeUndefined()
})

it('offers no retry when the same URL would fail again', async () => {
  const { live } = mockLiveFetch()
  await submit()
  const message = 'Repository not found, or it is private'
  live[0].send('error', { message, can_retry: false, wait_seconds: 0 })
  await settle()
  expect(app.find('[role=alert]').text()).toBe(message)
  expect(button('Try again')).toBeUndefined()
  // A different failure afterwards can be retried again.
  await submit()
  live[1].end()
  await settle()
  expect(button('Try again')).toBeDefined()
})

it('reports a stream that ends early', async () => {
  const { live } = mockLiveFetch()
  await submit()
  live[0].send('progress', progress('clone', 'Cloning the repository', 0, 1))
  live[0].end()
  await settle()
  expect(app.find('[role=alert]').text()).toContain('Connection lost. Try again')
})

it('keeps the last analyzed repo when a later analysis fails', async () => {
  const { live } = mockLiveFetch()
  await submit()
  live[0].send('done', DONE)
  await settle()
  await submit('https://github.com/a/missing')
  expect(app.find('.summary').exists()).toBe(false) // hidden while running
  live[1].send('error', { message: 'Repository not found, or it is private' })
  await settle()
  expect(app.find('.summary').text()).toContain('pallets/flask')
})

it('shows text from the server as text, never as HTML', async () => {
  const { live } = mockLiveFetch()
  await submit()
  live[0].send('error', { message: '<img src=x onerror=alert(1)>' })
  await settle()
  expect(app.find('img').exists()).toBe(false)
  expect(app.find('[role=alert]').text()).toContain('<img src=x')
})
