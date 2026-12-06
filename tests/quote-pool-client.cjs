const assert = require('node:assert/strict');
const fs = require('node:fs');
for (const file of ['components/RecordsApp.tsx', 'components/GlobalSectionNav.tsx', 'lib/workspaceRouting.ts', 'lib/workspaceBootstrap.ts', 'lib/apiRequestRoutes.ts']) {
  assert.doesNotMatch(fs.readFileSync(file,'utf8'), /quote-pool|quotePool|QuotePool/);
}
assert.match(fs.readFileSync('lib/apiRequestRoutes.ts','utf8'), /\/api\/quotes"/);
