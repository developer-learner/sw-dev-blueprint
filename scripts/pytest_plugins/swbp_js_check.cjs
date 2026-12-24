'use strict';
// The analysis behind swbp_js_check.py (D-290). node's own acorn does the
// parsing, so nothing is installed and no project code runs.
const fs = require('fs');
const path = require('path');
const acorn = require('internal/deps/acorn/acorn/dist/acorn');

const request = JSON.parse(fs.readFileSync(0, 'utf8'));
const pending = new Set(request.pending);
const NODE_SCRIPT = ['require', 'module', 'exports', 'process', 'Buffer', 'global', '__dirname', '__filename', 'setImmediate'];

function walk(dir, out) {
  if (!fs.existsSync(dir)) return out;
  if (fs.statSync(dir).isFile()) { out.push(path.normalize(dir)); return out; }
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === 'node_modules' || entry.name.startsWith('.')) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(full, out); else if (entry.isFile()) out.push(full);
  }
  return out;
}
const isJs = file => /\.m?js$/.test(file);

// --- one version of the project: the one here, or the one before -------------

function version(top) {
  const cache = new Map();
  const project = [...new Set(request.roots.flatMap(root => walk(path.join(top, root), [])))].map(file => path.relative(top, file));
  const exists = file => fs.existsSync(path.join(top, file));
  const read = file => fs.readFileSync(path.join(top, file), 'utf8');

  function parsed(file) {
    if (cache.has(file)) return cache.get(file);
    const options = { ecmaVersion: 'latest', locations: true, allowHashBang: true };
    let result = null;
    const text = read(file);
    try {
      result = { text, kind: 'module', ast: acorn.parse(text, { ...options, sourceType: 'module' }) };
    } catch (error) {
      try {
        if (file.endsWith('.mjs')) throw error;
        result = { text, kind: 'script', ast: acorn.parse(text, { ...options, sourceType: 'script', allowReturnOutsideFunction: false }) };
      } catch (other) {
        const said = /^\s*(import|export)\b/m.test(text) ? error : other;
        result = { text, error: said.message };
      }
    }
    if (result.ast && result.kind === 'module' && !result.ast.body.some(node => /^(Import|Export)/.test(node.type))) result.kind = 'script';
    cache.set(file, result);
    return result;
  }

  // The project file an import names; undefined when it is not ours to judge.
  function target(from, specifier) {
    const clean = specifier.replace(/[?#].*$/, '');
    if (clean.startsWith('./') || clean.startsWith('../')) return path.normalize(path.join(path.dirname(from), clean));
    if (!clean.startsWith('/') || clean.startsWith('//')) return undefined;
    const served = project.filter(file => ('/' + file).endsWith(clean));
    return served.length === 1 ? served[0] : undefined;
  }

  // Exported names; null when they cannot be known.
  function exported(file, seen = new Set()) {
    if (seen.has(file)) return new Set();
    seen.add(file);
    if (!isJs(file) || !exists(file)) return null;
    const { ast } = parsed(file);
    if (!ast) return null;
    const names = new Set();
    for (const node of ast.body) {
      if (node.type === 'ExportDefaultDeclaration') names.add('default');
      if (node.type === 'ExportNamedDeclaration') {
        for (const item of node.specifiers) names.add(item.exported.name ?? item.exported.value);
        if (node.declaration) for (const name of declared(node.declaration)) names.add(name);
      }
      if (node.type === 'ExportAllDeclaration') {
        if (node.exported) { names.add(node.exported.name ?? node.exported.value); continue; }
        const from = target(file, node.source.value);
        const more = from && exported(from, seen);
        if (!more) return null;
        for (const name of more) if (name !== 'default') names.add(name);
      }
    }
    return names;
  }

  function imports(file) {
    const { ast } = parsed(file);
    const found = [];
    if (!ast) return found;
    for (const node of ast.body) {
      if (!node.source) continue;
      const names = (node.specifiers ?? []).map(item =>
        item.type === 'ImportDefaultSpecifier' ? 'default'
          : item.type === 'ImportSpecifier' ? item.imported.name ?? item.imported.value
            : item.type === 'ExportSpecifier' ? item.local.name ?? item.local.value : null).filter(Boolean);
      found.push({ specifier: node.source.value, names, line: node.loc.start.line });
    }
    return found;
  }

  function linkProblems(file, only) {
    const problems = [];
    for (const { specifier, names, line } of imports(file)) {
      const to = target(file, specifier);
      if (!to || (only && to !== only) || pending.has(to)) continue;
      if (!exists(to)) { problems.push([file, line, `imports ${specifier}, which does not exist`]); continue; }
      const has = exported(to);
      const missing = has ? names.filter(name => !has.has(name)) : [];
      if (missing.length) problems.push([file, line, `imports ${missing.join(', ')} from ${specifier}, which does not export ${missing.length > 1 ? 'them' : 'it'}`]);
    }
    return problems;
  }

  // Names other files of the project put on the page's global scope, or take
  // from it: a library loaded from elsewhere is declared nowhere here.
  function shared(self) {
    const names = new Set();
    for (const file of project) {
      if (!/\.(m?js|html?)$/.test(file)) continue;
      const text = read(file);
      for (const m of text.matchAll(/\b(?:window|globalThis|self)\.([\w$]+)\s*=(?!=)/g)) names.add(m[1]);
      if (!isJs(file)) for (const m of text.matchAll(/\b(?:var|let|const|function|class)\s+([\w$]+)/g)) names.add(m[1]);
      else if (!parsed(file).ast) continue;
      if (isJs(file) && file !== self) for (const name of references(parsed(file).ast).free.keys()) names.add(name);
      if (isJs(file) && parsed(file).kind === 'script') for (const node of parsed(file).ast.body) for (const name of declared(node)) names.add(name);
    }
    return names;
  }

  function undeclared(file, known) {
    const { ast, kind, text } = parsed(file);
    if (!ast) return [];
    const allowed = new Set(kind === 'script' ? NODE_SCRIPT : []);
    for (const m of text.matchAll(/\/\*\s*globals?\s+([^*]*)\*\//g)) for (const name of m[1].split(/[\s,]+/)) allowed.add(name.split(':')[0]);
    const { free, guarded } = references(ast);
    return [...free].filter(([name]) => !known.has(name) && !allowed.has(name) && !guarded.has(name))
      .map(([name, line]) => [file, line, `uses ${name}, which is not declared, imported or built in`]);
  }

  // Everything wrong with one file, and with the files that import it.
  function problems(file) {
    if (!exists(file)) return [];
    const known = new Set([...request.names, 'undefined', ...shared(file)]);
    const users = project.filter(other => isJs(other) && other !== file && !pending.has(other)
      && imports(other).some(entry => target(other, entry.specifier) === file));
    return [...linkProblems(file), ...users.flatMap(other => linkProblems(other, file)), ...undeclared(file, known)];
  }

  return { parsed, problems };
}

// --- scopes -----------------------------------------------------------------

function patternNames(node, out = []) {
  if (!node) return out;
  if (node.type === 'Identifier') out.push(node.name);
  else if (node.type === 'ObjectPattern') for (const p of node.properties) patternNames(p.type === 'RestElement' ? p.argument : p.value, out);
  else if (node.type === 'ArrayPattern') for (const e of node.elements) patternNames(e, out);
  else if (node.type === 'AssignmentPattern') patternNames(node.left, out);
  else if (node.type === 'RestElement') patternNames(node.argument, out);
  return out;
}

function declared(node) {
  if (node.type === 'VariableDeclaration') return node.declarations.flatMap(d => patternNames(d.id));
  if ((node.type === 'FunctionDeclaration' || node.type === 'ClassDeclaration') && node.id) return [node.id.name];
  if (node.type === 'ImportDeclaration') return node.specifiers.map(s => s.local.name);
  if (node.type === 'ExportNamedDeclaration' && node.declaration) return declared(node.declaration);
  if (node.type === 'ExportDefaultDeclaration') return declared(node.declaration);
  return [];
}

const isFunction = node => /Function/.test(node.type);
const children = node => Object.entries(node).filter(([key]) => key !== 'loc')
  .flatMap(([, value]) => (Array.isArray(value) ? value : [value])).filter(value => value && typeof value.type === 'string');

// `var` belongs to the function around it, however deep the block it is in.
function varNames(node, out = []) {
  for (const child of children(node)) {
    if (isFunction(child) || child.type === 'StaticBlock') continue;
    if (child.type === 'VariableDeclaration' && child.kind === 'var') out.push(...declared(child));
    varNames(child, out);
  }
  return out;
}

function references(ast) {
  const free = new Map();
  const guarded = new Set();
  const use = (node, scopes) => {
    if (!scopes.some(scope => scope.has(node.name)) && !free.has(node.name)) free.set(node.name, node.loc.start.line);
  };
  const blockScope = list => new Set(list.flatMap(declared));
  function visit(node, scopes) {
    if (!node) return;
    const go = (child, extra) => visit(child, extra ? [extra, ...scopes] : scopes);
    if (isFunction(node)) {
      const own = new Set([...node.params.flatMap(p => patternNames(p)), ...varNames(node.body)]);
      if (node.type !== 'ArrowFunctionExpression') own.add('arguments');
      if (node.id) own.add(node.id.name);
      for (const param of node.params) pattern(param, [own, ...scopes]);
      visit(node.body, [own, ...scopes]);
      return;
    }
    switch (node.type) {
      case 'Identifier': use(node, scopes); return;
      case 'Program': case 'BlockStatement': case 'StaticBlock': {
        const own = blockScope(node.body);
        if (node.type !== 'BlockStatement') for (const name of varNames(node)) own.add(name);
        node.body.forEach(child => go(child, own));
        return;
      }
      case 'SwitchStatement': {
        go(node.discriminant);
        const own = blockScope(node.cases.flatMap(c => c.consequent));
        for (const c of node.cases) { go(c.test, own); c.consequent.forEach(child => go(child, own)); }
        return;
      }
      case 'ForStatement': case 'ForInStatement': case 'ForOfStatement': {
        const head = node.init ?? node.left;
        const own = new Set(head && head.type === 'VariableDeclaration' ? declared(head) : []);
        children(node).forEach(child => (child === node.left && child.type !== 'VariableDeclaration' ? pattern(child, scopes) : go(child, own)));
        return;
      }
      case 'CatchClause': {
        const own = new Set(patternNames(node.param));
        if (node.param) pattern(node.param, [own, ...scopes]);
        go(node.body, own);
        return;
      }
      case 'ClassDeclaration': case 'ClassExpression': {
        const own = new Set(node.id ? [node.id.name] : []);
        go(node.superClass, own);
        go(node.body, own);
        return;
      }
      case 'VariableDeclaration':
        for (const d of node.declarations) { pattern(d.id, scopes); go(d.init); }
        return;
      case 'AssignmentExpression': pattern(node.left, scopes); go(node.right); return;
      case 'MemberExpression': go(node.object); if (node.computed) go(node.property); return;
      case 'Property': case 'MethodDefinition': case 'PropertyDefinition':
        if (node.computed) go(node.key);
        go(node.value);
        return;
      case 'UnaryExpression':
        if (node.operator === 'typeof' && node.argument.type === 'Identifier') { guarded.add(node.argument.name); return; }
        go(node.argument);
        return;
      case 'LabeledStatement': go(node.body); return;
      case 'ImportDeclaration': case 'ExportAllDeclaration': case 'BreakStatement': case 'ContinueStatement': case 'MetaProperty': return;
      case 'ExportNamedDeclaration':
        go(node.declaration);
        if (!node.source) for (const item of node.specifiers) go(item.local);
        return;
      default: children(node).forEach(child => go(child));
    }
  }
  // Binding and assignment targets: their names, defaults and computed keys.
  function pattern(node, scopes) {
    if (!node) return;
    if (node.type === 'ObjectPattern') {
      for (const p of node.properties) {
        if (p.type === 'RestElement') { pattern(p.argument, scopes); continue; }
        if (p.computed) visit(p.key, scopes);
        pattern(p.value, scopes);
      }
    } else if (node.type === 'ArrayPattern') node.elements.forEach(e => pattern(e, scopes));
    else if (node.type === 'AssignmentPattern') { pattern(node.left, scopes); visit(node.right, scopes); }
    else if (node.type === 'RestElement') pattern(node.argument, scopes);
    else visit(node, scopes);
  }
  visit(ast, []);
  return { free, guarded };
}

// --- the report -------------------------------------------------------------

const now = version('.');
const before = request.base && version(request.base);
const report = new Set();
for (const file of request.files.map(f => path.normalize(f))) {
  const { error } = now.parsed(file);
  if (error) { report.add(`${file}: does not parse: ${error}`); continue; }
  const old = new Set((before ? before.problems(file) : []).map(([where, , text]) => `${where} ${text}`));
  for (const [where, line, text] of now.problems(file)) if (!old.has(`${where} ${text}`)) report.add(`${where}:${line}: ${text}`);
}
if (report.size) console.log([...report].join('\n'));
process.exitCode = report.size ? 1 : 0;
