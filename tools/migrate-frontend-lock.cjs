// One-time structural migration: preserve the two existing lockfiles' exact versions.
const fs = require('node:fs');
const path = require('node:path');
const cp = require('node:child_process');
const root = path.resolve(__dirname, '..');
const legacy = ['admin', 'web'].map(name => JSON.parse(cp.execFileSync('git',
  ['show', 'HEAD:frontend/' + name + '/package-lock.json'], { cwd: root, encoding: 'utf8' })));
const manifestPath = path.join(root, 'frontend/package.json');
const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
for (const section of ['dependencies', 'devDependencies']) {
  for (const name of Object.keys(manifest[section])) {
    const item = legacy[0].packages['node_modules/' + name];
    if (!item) throw new Error('Missing locked dependency: ' + name);
    manifest[section][name] = item.version;
  }
}
fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');
const packages = { '': { name: manifest.name, workspaces: manifest.workspaces,
  dependencies: manifest.dependencies, devDependencies: manifest.devDependencies } };
for (const archive of legacy) {
  for (const [location, original] of Object.entries(archive.packages)) {
    if (!location) continue;
    if (packages[location] && packages[location].version !== original.version) {
      throw new Error('Different legacy versions require explicit review: ' + location);
    }
    const item = { ...original };
    if (item.resolved?.startsWith('https:')) {
      const name = item.name || location.split('node_modules/').at(-1);
      const filename = name.split('/').at(-1) + '-' + item.version + '.tgz';
      item.resolved = 'https://registry.npmjs.org/' + name + '/-/' + filename;
    }
    packages[location] = item;
  }
}
for (const name of ['admin', 'web']) {
  const application = JSON.parse(fs.readFileSync(path.join(root, 'frontend', name, 'package.json'), 'utf8'));
  packages[name] = { name, version: application.version, dependencies: application.dependencies };
  packages['node_modules/' + name] = { resolved: name, link: true };
}
fs.writeFileSync(path.join(root, 'frontend/package-lock.json'), JSON.stringify({
  name: manifest.name, lockfileVersion: 3, requires: true, packages
}, null, 2) + '\n');
console.log('Merged identical legacy versions into one workspace lockfile');
