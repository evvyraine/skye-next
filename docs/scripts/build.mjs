import {spawnSync} from 'node:child_process';
import {mkdir, readdir, writeFile} from 'node:fs/promises';

const result = spawnSync('yfm', ['build', '-i', 'site', '-o', 'build', ...process.argv.slice(2)], {
  stdio: 'inherit',
});
if (result.error) throw result.error;
if (result.status !== 0) process.exit(result.status ?? 1);

function redirect(destination) {
  return `<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<meta http-equiv="refresh" content="0; url=${destination}">
<title>Skye</title>
<a href="${destination}">Skye</a>
<script>location.replace(${JSON.stringify(destination)} + location.search + location.hash)</script>
</html>
`;
}

for (const lang of ['en', 'ru']) {
  const files = await readdir(`site/${lang}`);
  for (const file of files.filter((name) => name.endsWith('.md'))) {
    const slug = file.slice(0, -3);
    const page = slug === 'quickstart' ? 'chat' : slug;
    if (slug === 'quickstart') {
      await writeFile(`build/${lang}/quickstart.html`, redirect('chat.html'));
    }
    if (slug !== 'index') {
      await mkdir(`build/${lang}/${slug}`, {recursive: true});
      await writeFile(`build/${lang}/${slug}/index.html`, redirect(`../${page}.html`));
    }
    if (lang === 'en' && slug !== 'index') {
      await writeFile(`build/${slug}.html`, redirect(`en/${page}.html`));
      await mkdir(`build/${slug}`, {recursive: true});
      await writeFile(`build/${slug}/index.html`, redirect(`../en/${page}.html`));
    }
  }
}
await writeFile('build/.nojekyll', '');
