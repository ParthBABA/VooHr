import fs from 'fs';
import vm from 'vm';

const code = fs.readFileSync('static/phone-input.js', 'utf8');
function makeEl(tag){
  return {
    tagName: tag.toUpperCase(), children: [], style: {}, className: '', dataset: {}, attributes: {},
    _listeners: {}, value: '', textContent: '', innerHTML: '', id: '', placeholder: '', autocomplete: '',
    parentNode: null, scrollIntoView(){}, focus(){},
    setAttribute(k,v){ this.attributes[k]=String(v); if(k==='id') this.id=v; if(k.startsWith('aria-')) this.attributes[k]=v; },
    getAttribute(k){ return this.attributes[k]; },
    appendChild(ch){ ch.parentNode=this; this.children.push(ch); return ch; },
    addEventListener(ev,fn){ (this._listeners[ev]=this._listeners[ev]||[]).push(fn); },
    dispatchEvent(ev){ (this._listeners[ev.type]||[]).forEach(fn=>fn(ev)); return true; },
    querySelector(sel){ return this.children.find(c=>c.className && sel.includes(c.className.split(' ')[0])) || null; },
    querySelectorAll(){ return []; }, contains(t){ return t===this; },
    classList:{ _s:new Set(), add(n){this._s.add(n);}, remove(n){this._s.delete(n);}, contains(n){return this._s.has(n);} }
  };
}
function makeInput(){
  const input = makeEl('input'); input.value='';
  const parent = makeEl('div');
  parent.insertBefore = function(ch){ ch.parentNode=this; this.children.push(ch); return ch; };
  input.parentNode = parent;
  return input;
}
const sandbox = { window:{}, document:{ createElement: makeEl, createEvent: ()=>({initEvent(type){ this.type=type; }}), addEventListener(){} }, console, Event:function(type,opts){ this.type=type; this.bubbles=opts&&opts.bubbles; }, requestAnimationFrame: fn=>fn() };
vm.createContext(sandbox); vm.runInContext(code, sandbox);
const P = sandbox.window.PhoneInput;
let pass=0, fail=0;
function test(name, fn){
  try { fn(); pass++; console.log('PASS', name); }
  catch(e){ fail++; console.log('FAIL', name, e.message); console.error(e.stack); }
}
function assert(cond, msg){ if(!cond) throw new Error(msg||'assertion'); }

test('detect saved IN number (longest prefix)', () => {
  const d = P._detectFromFullNumber('917983582371');
  assert(d && d.country.iso==='IN' && d.national==='7983582371', JSON.stringify(d));
});
test('detect pasted +91 number', () => {
  const d = P._detectFromFullNumber('917983582371');
  assert(d.country.dial==='91', 'dial');
});
test('detect US number', () => {
  const d = P._detectFromFullNumber('14155551234');
  assert(d && d.country.iso==='US' && d.national==='4155551234', JSON.stringify(d));
});
test('detect GB number', () => {
  const d = P._detectFromFullNumber('447400123456');
  assert(d && d.country.iso==='GB' && d.national==='7400123456', JSON.stringify(d));
});
test('normalize strips trunk 0', () => {
  assert(P._normalizeNational('44','07400123456')==='7400123456');
});
test('normalize strips pasted dial prefix', () => {
  assert(P._normalizeNational('91','917983582371')==='7983582371');
});
test('mount/setValue splits country+national', () => {
  const input = makeInput();
  const api = P.mount(input,{defaultCountry:'IN'});
  api.setValue('917983582371');
  assert(api.getCountry().iso==='IN', 'iso');
  assert(api.getNational()==='7983582371', 'nat '+api.getNational());
  assert(api.getE164()==='917983582371', 'e164 '+api.getE164());
});
test('validation limits (7-15 total, 6-14 national)', () => {
  const input = makeInput();
  const api = P.mount(input,{defaultCountry:'IN'});
  api.setCountry('IN');
  api.setValue('12345'); // too short
  assert(api.isValid()===false, 'short');
  api.setCountry('IN');
  input.value = '123456789012345'; // force raw long national (bypasses setValue auto-detect)
  assert(api.isValid()===false, 'long');
  api.setValue('7983582371');
  assert(api.isValid()===true, 'ok');
  // pasted full number should also validate
  api.setValue('+91 7983582371');
  assert(api.getE164()==='917983582371', 'pasted e164');
  assert(api.isValid()===true, 'pasted valid');
});
test('filter search matches name/iso/dial', () => {
  const countries = P._countries;
  const q='india'; assert(countries.filter(c=>c.name.toLowerCase().includes(q)||c.iso.toLowerCase().includes(q)||c.dial.includes(q)).some(c=>c.iso==='IN'));
  const q2='91'; assert(countries.filter(c=>c.name.toLowerCase().includes(q2)||c.iso.toLowerCase().includes(q2)||c.dial.includes(q2)).some(c=>c.iso==='IN'));
  const q3='+44'; const d3=q3.replace(/[^0-9]/g,''); assert(countries.filter(c=>c.dial.indexOf(d3)===0).some(c=>c.iso==='GB'));
});
test('default country is IN', () => {
  const input2 = makeInput();
  const api = P.mount(input2,{defaultCountry:'IN'});
  assert(api.getCountry().iso==='IN');
});

console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail?1:0);
