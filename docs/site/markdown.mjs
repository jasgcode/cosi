import { existsSync, statSync } from 'node:fs'
import { dirname, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { renderMermaidSVG } from 'beautiful-mermaid'
import { visit } from 'unist-util-visit'
import { pages } from './pages.mjs'

const root = fileURLToPath(new URL('../../', import.meta.url))

export function repositoryMarkdown({ base }) {
  return (tree, file) => {
    const page = pages.get(relative(root, file.path))
    if (!page) return
    file.data.astro.frontmatter.slug = page === 'index' ? '/' : page
    if (tree.children[0]?.depth === 1) tree.children.shift()

    visit(tree, 'link', (node) => {
      if (/^(?:[a-z]+:|#)/i.test(node.url)) return
      const [name, hash] = node.url.split('#')
      const path = resolve(dirname(file.path), name)
      const source = relative(root, path)
      if (!existsSync(path)) file.fail('Missing repository file ' + source, node)
      const slug = pages.get(source)
      if (slug) {
        const route = slug === 'index' ? base : base + slug + '/'
        node.url = hash ? route + '#' + hash : route
      } else {
        const kind = statSync(path).isDirectory() ? 'tree' : 'blob'
        const url = new URL(`https://github.com/jasgcode/cosi/${kind}/main/${source}`)
        if (hash) url.hash = hash
        node.url = url.href
      }
    })

    visit(tree, 'code', (node) => {
      if (node.lang === 'pycon') node.lang = 'python'
      if (node.lang !== 'mermaid') return
      const svg = renderMermaidSVG(node.value, { accent: '#325bd6', font: 'system-ui' })
      const local = svg.replace(/@import url\([^)]+\);/g, '')
      node.type = 'image'
      node.alt = 'Flowchart for ' + file.stem
      node.url = 'data:image/svg+xml;base64,' + Buffer.from(local).toString('base64')
    })
  }
}
