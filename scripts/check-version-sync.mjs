// Fails when skill/SKILL.md metadata.version disagrees with package.json version.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const root = new URL('..', import.meta.url)
const pkgPath = fileURLToPath(new URL('package.json', root))
const skillPath = fileURLToPath(new URL('skill/SKILL.md', root))

const pkgVersion = JSON.parse(readFileSync(pkgPath, 'utf8')).version
const skill = readFileSync(skillPath, 'utf8')

const frontmatter = /^---\r?\n([\s\S]*?)\r?\n---/.exec(skill)
const match = frontmatter && /^\s+version:\s*["']?([^"'\s]+)["']?\s*$/m.exec(frontmatter[1])

if (!match) {
  console.error(`version-sync: no metadata.version found in the front matter of ${skillPath}`)
  process.exit(1)
}
if (match[1] !== pkgVersion) {
  console.error(`version-sync: skill/SKILL.md metadata.version is ${match[1]} but package.json version is ${pkgVersion}`)
  process.exit(1)
}
console.log(`version-sync: ok (${pkgVersion})`)
