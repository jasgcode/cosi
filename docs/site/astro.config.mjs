import { unified } from '@astrojs/markdown-remark'
import starlight from '@astrojs/starlight'
import { defineConfig } from 'astro/config'
import linksValidator from 'starlight-links-validator'
import { sidebar } from './pages.mjs'
import { repositoryMarkdown } from './markdown.mjs'

const site = process.env.COSI_DOCS_URL ? new URL(process.env.COSI_DOCS_URL) : undefined
const base = site?.pathname ?? '/'

export default defineConfig({
  site: site?.origin,
  base,
  devToolbar: { enabled: false },
  markdown: { processor: unified({ remarkPlugins: [[repositoryMarkdown, { base }]] }) },
  integrations: [
    starlight({
      title: 'COSI',
      logo: { src: './public/favicon.svg' },
      description: 'Study agent handoffs and inspect the evidence from robotics experiments.',
      sidebar,
      markdown: { processedDirs: ['../..'] },
      plugins: [linksValidator({ errorOnInvalidHashes: true, sameSitePolicy: 'validate', exclude: ['/'] })],
    }),
  ],
})
