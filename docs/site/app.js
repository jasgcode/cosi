const one = selector => document.querySelector(selector)
const all = selector => [...document.querySelectorAll(selector)]
const chapters = all('nav a')
const dialog = one('dialog')
const search = one('input')
const icon = d => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+d+'"/></svg>'
const symbols = {
  start:'M3 4q5-2 9 1 4-3 9-1v16q-5-2-9 1-4-3-9-1ZM12 5v16',
  handoff:'M3 7h17l-4-4M21 17H4l4 4',
  policy:'m7 7-5 5 5 5m10-10 5 5-5 5m-4-14-2 18',
  agent:'M3 4h18v16H3ZM6 9l3 3-3 3m6 0h5',
  manifest:'M5 2h9l5 5v15H5ZM14 2v6h5M9 12h6m-6 4h6',
  episodes:'M3 19V9m6 10V4m6 15v-6m6 6V6',
  journal:'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l4 2',
  architecture:'M12 2 2 7l10 5 10-5ZM2 12l10 5 10-5M2 17l10 5 10-5',
  supervision:'M12 2 3 6v5q1 7 9 11 8-4 9-11V6ZM8 12l3 3 5-6',
  execution:'M1 12h6l3-9 4 18 3-9h6',
  packs:'M12 2 2 7v10l10 5 10-5V7ZM2 7l10 5 10-5m-10 5v10M7 4.5l10 5',
  ur7e:'M3 21h12l-2-4H5ZM6 17 9 5l4 1-3 11M9 5l2-3 9 6-2 3-6-4m8 1 2 4-3 3-3-1 2-3',
  checks:'M21 12a9 9 0 1 1-9-9q3 0 5 1M8 11l4 4L22 4',
  contribute:'M7 8v8m0-8a3 3 0 1 0-.01 0M7 22a3 3 0 1 0-.01 0M17 8a3 3 0 1 0-.01 0M17 8q0 6-7 6H7'
}
for (const a of chapters) a.insertAdjacentHTML('afterbegin',icon(symbols[a.hash.slice(1)]))
const copyIcon = icon('M9 9h12v12H9ZM15 6V3H3v12h3')
function copy(button, read) {
  button.insertAdjacentHTML('afterbegin',copyIcon)
  const label = button.innerHTML
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(read())
      button.textContent = 'Copied'
    } catch { window.prompt('Copy this text',read()) }
    setTimeout(() => button.innerHTML = label, 1400)
  }
}
for (const pre of all('pre')) {
  const button = document.createElement('button')
  button.setAttribute('aria-label','Copy code')
  pre.append(button)
  copy(button, () => pre.querySelector('code').textContent)
}
copy(one('#link'), () => location.href)
function menu(open) {
  one('nav').classList.toggle('open',open)
  one('#menu').setAttribute('aria-expanded',open)
}
one('#menu').onclick = () => menu(!one('nav').classList.contains('open'))
one('nav').onclick = () => menu(false)
one('main').onclick = () => menu(false)
one('#theme').onclick = () => document.documentElement.classList.toggle('dark')
function markSection() {
  const links = all('aside div a')
  const current = links.findLast(a => one(a.hash).getBoundingClientRect().top < 130) || links[0]
  for (const a of links) a.classList.toggle('active', a === current)
}
function showPage() {
  const target = document.getElementById(location.hash.slice(1))
  const page = target?.closest('article') || one('#start')
  const index = chapters.findIndex(a => a.hash === '#' + page.id)
  document.title = chapters[index].textContent + ' · COSI Docs'
  for (const a of chapters) {
    a.classList.toggle('active',a === chapters[index])
    if (a === chapters[index]) a.setAttribute('aria-current','page')
    else a.removeAttribute('aria-current')
  }
  for (const article of all('article')) article.hidden = article !== page
  one('#arm').hidden = page.id !== 'start'
  const toc = one('aside div')
  toc.replaceChildren()
  for (const h of page.querySelectorAll('h2,h3')) {
    const link = document.createElement('a')
    link.href = '#' + h.id
    link.textContent = h.textContent
    toc.append(link)
  }
  one('aside strong').hidden = !toc.childElementCount
  const foot = one('footer')
  foot.replaceChildren()
  for (const i of [index-1,index+1]) {
    const a = chapters[i]
    const item = document.createElement(a ? 'a' : 'div')
    if (a) {
      item.href = a.hash
      item.innerHTML = '<span>'+(i < index ? 'Previous' : 'Next')+'</span>'+a.textContent
    }
    foot.append(item)
  }
  window.scrollTo(0, target && target !== page ? target.getBoundingClientRect().top + scrollY - 90 : 0)
  markSection()
}
addEventListener('hashchange',showPage)
addEventListener('scroll',markSection)
showPage()
const entries = []
for (const a of chapters) {
  for (const block of one(a.hash).children) {
    if (/^H[123]$/.test(block.tagName)) {
      const label = a.textContent + (block.id ? ' / '+block.textContent : '')
      entries.push({label,href:block.id ? '#'+block.id : a.hash,body:label.toLowerCase()})
    } else if (block.tagName !== 'SMALL') entries.at(-1).body += ' '+block.textContent.toLowerCase()
  }
}
function results() {
  const query = search.value.trim().toLowerCase()
  const list = one('dialog section')
  list.replaceChildren()
  const matches = entries.filter(e => query ? e.body.includes(query) : !e.label.includes(' / '))
  for (const e of matches.sort((a,b) => Number(b.label.toLowerCase().includes(query))-Number(a.label.toLowerCase().includes(query)))) {
    const link = document.createElement('a')
    link.href = e.href
    link.textContent = e.label
    link.onclick = () => dialog.close()
    list.append(link)
  }
  if (!matches.length) list.textContent = 'No matches. Try “handoff” or “journal”.'
}
search.oninput = results
one('#find').onclick = () => {
  menu(false)
  search.value = ''
  results()
  dialog.showModal()
  search.focus()
}
dialog.onclick = e => { if (e.target === dialog) dialog.close() }
addEventListener('keydown', e => {
  if (e.key === 'Escape') menu(false)
  if (dialog.open) {
    if (e.key === 'Enter' && e.target === search) one('dialog a')?.click()
  } else if (e.key === '/' || ((e.ctrlKey || e.metaKey) && e.key === 'k')) {
    e.preventDefault()
    one('#find').click()
  }
})
