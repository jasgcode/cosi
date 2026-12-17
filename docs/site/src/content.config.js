import { readFileSync } from 'node:fs'
import { docsSchema } from '@astrojs/starlight/schema'
import { defineCollection } from 'astro:content'
import { glob } from 'astro/loaders'
import { pages } from '../pages.mjs'

export const collections = {
  docs: defineCollection({
    loader: glob({
      base: '../../',
      pattern: [...pages.keys()],
      generateId({ entry, base, data }) {
        const markdown = readFileSync(new URL(entry, base), 'utf8')
        data.title = markdown.match(/^# (.+)$/m)?.[1]
        return pages.get(entry)
      },
    }),
    schema: docsSchema(),
  }),
}
