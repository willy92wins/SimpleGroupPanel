'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const sourcePath = path.join(__dirname, '..', 'sgpanel', 'static', 'inventory-db.js');
const source = fs.readFileSync(sourcePath, 'utf8');
const namedStart = source.indexOf('  function nameOf(item)');
const namedEnd = source.indexOf('  function slotOf(item)', namedStart);
const first = source.indexOf('  function level(item)');
const last = source.indexOf('  function itemButton(item, cls, parent)', first);
assert.ok(namedStart >= 0 && namedEnd > namedStart && first >= 0 && last > first);
const helperSource = source.slice(namedStart, namedEnd) + '\n' + source.slice(first, last);

const intl = new Intl.NumberFormat('es-ES');
let formatCalls = 0;
const numbers = {
  format(value) {
    formatCalls += 1;
    return intl.format(value);
  },
};

const names = new Map([
  ['fallback_key', 'Nombre sintético'],
  ['parent_class', 'Cofre'],
]);
const conditions = {
  ok: ['+', 'Sano'],
  unknown: ['?', 'Estado desconocido'],
};

const sandbox = { names, conditions, numbers };
vm.createContext(sandbox);
vm.runInContext(
  helperSource + '\n' + 'globalThis.__helpers = { describe };',
  sandbox
);
const describe = sandbox.__helpers.describe;

function makeItem(overrides) {
  return Object.assign(
    {
      display_name: 'Objeto sintético',
      class: 'synthetic_item',
      flags: [],
      known: true,
      at: { kind: 'slot', slot: 1 },
      size: [1, 1],
      health: { explicit: true, level: 'ok' },
      quantity: { value: 1, max: null, approx: false },
      liquid: null,
    },
    overrides
  );
}

function expectLabel(item, parent, expected) {
  assert.equal(describe(item, parent), expected);
}

expectLabel(
  makeItem({
    display_name: '  Objeto de prueba  ',
    class: 'test_object',
    flags: [],
    fits: false,
    known: false,
    at: { kind: 'grid', col: 1, row: 2, flip: true },
    size: [2, 4],
    health: { explicit: true, level: 'ok' },
    quantity: { value: 12.5, max: 20, approx: true },
    liquid: { code: 512 },
  }),
  { display_name: 'Cofre', class: 'parent_class' },
  'Objeto de prueba · test_object · Cofre · Columna 2, fila 3, girado · 2×4 · Fuera de rejilla · Clase desconocida · + Sano · Cantidad ≈12,5 / 20 · Agua'
);

expectLabel(
  makeItem({
    display_name: '  ',
    class: 'fallback_key',
    flags: ['quantity_scale_unknown', 'state_unreadable'],
    known: true,
    at: { kind: 'slot', slot: 7 },
    size: null,
    health: { explicit: true, level: 'ok' },
    quantity: null,
    liquid: { code: 8192 },
  }),
  null,
  'Nombre sintético · fallback_key · Ranura 7 · Tamaño desconocido · ? Estado ilegible · Cantidad Cantidad desconocida · Gasolina'
);

expectLabel(
  makeItem({
    display_name: 'Vacío',
    class: 'empty_box',
    flags: [],
    known: true,
    at: { kind: 'slot', slot: 2 },
    size: [1, 1],
    health: { explicit: true, level: 'ok' },
    quantity: null,
    liquid: null,
  }),
  null,
  'Vacío · empty_box · Ranura 2 · 1×1 · + Sano'
);

expectLabel(
  makeItem({
    display_name: 'Cero',
    class: 'zero_item',
    quantity: { value: 0, max: null, approx: false },
  }),
  null,
  'Cero · zero_item · Ranura 1 · 1×1 · + Sano · Cantidad 0'
);

expectLabel(
  makeItem({
    display_name: 'Caja',
    class: 'box',
    at: { kind: 'slot', slot: 4 },
    size: [3, 3],
    health: { explicit: false, level: 'ok' },
    quantity: { value: 7, max: 9, approx: false },
    liquid: { code: 77, name: 'Aceite' },
  }),
  null,
  'Caja · box · Ranura 4 · 3×3 · ? Estado no guardado · Cantidad 7 / 9 · Aceite'
);

expectLabel(
  makeItem({
    display_name: '',
    class: 'foo_barBaz',
    at: { kind: 'slot', slot: 0 },
    size: [0, 0],
    health: { explicit: true, level: 'missing_level' },
    quantity: { value: 3, max: null, approx: true },
    liquid: { code: 77 },
  }),
  null,
  'foo bar Baz · foo_barBaz · Ranura 0 · 0×0 · ? Estado desconocido · Cantidad ≈3 · Líquido 77'
);

formatCalls = 0;
for (let i = 0; i < 1000; i += 1) {
  const value = i + 0.5;
  const max = i + 1000;
  const approx = i % 3 === 0;
  const item = makeItem({
    display_name: 'Fila ' + i,
    class: 'synthetic_row',
    quantity: { value, max, approx },
  });
  const expectedQuantity = (approx ? '≈' : '') + intl.format(value) + ' / ' + intl.format(max);
  const expected = 'Fila ' + i + ' · synthetic_row · Ranura 1 · 1×1 · + Sano · Cantidad ' + expectedQuantity;
  assert.equal(describe(item, null), expected);
}
assert.equal(formatCalls, 2000, 'one value and one maximum must be formatted once each per label');

console.log('inventory-db describe formatter regression passed');
