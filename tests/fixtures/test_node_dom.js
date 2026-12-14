class Element {
  constructor(tag, attrs = {}, text = '', children = []) {
    this.tagName = tag.toUpperCase();
    this.attrs = attrs;
    this.innerText = text;
    this.textContent = text;
    this.children = [];
    this.parentElement = null;
    for (const c of children) {
      this.appendChild(c);
    }
  }

  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    this.updateText();
  }

  updateText() {
    let t = this.attrs.text || '';
    for (const ch of this.children) {
      t += ' ' + (ch.innerText || '');
    }
    this.innerText = t.trim();
    this.textContent = this.innerText;
  }

  querySelector(selector) {
    const all = this.querySelectorAll(selector);
    return all.length ? all[0] : null;
  }

  closest(selector) {
    let p = this;
    while (p) {
      if (p.matches(selector)) return p;
      p = p.parentElement;
    }
    return null;
  }

  matches(selector) {
    if (selector.startsWith('.')) {
      const cls = selector.slice(1);
      return (this.attrs.class || '').split(/\s+/).includes(cls);
    }
    if (selector.startsWith('#')) {
      return this.attrs.id === selector.slice(1);
    }
    if (selector.startsWith('[') && selector.endsWith(']')) {
      const attr = selector.slice(1, -1);
      if (attr.includes('=')) {
        const [k, v] = attr.split('=').map(s => s.replace(/^["']|["']$/g, ''));
        return this.attrs[k] === v;
      }
      return attr in this.attrs;
    }
    return this.tagName.toLowerCase() === selector.toLowerCase();
  }

  querySelectorAll(selector) {
    const results = [];
    const selectors = selector.split(',').map(s => s.trim());
    
    function walk(node) {
      for (const ch of node.children) {
        if (selectors.some(sel => ch.matches(sel))) {
          results.push(ch);
        }
        walk(ch);
      }
    }
    walk(this);
    return results;
  }
}

// Build multi-pane DOM fixture:
// Body
//   - Sidebar [data-cascade-id="conv-1"]
//     - Link
//   - Main Chat Area
//     - Card 1 (old history card, resolved, no action buttons)
//       - Text: "Yes, allow this time"
//     - Outer Container holding pending card
//       - Card 2 (pending approval card)
//         - Text: "Yes, allow this time"
//         - Button: "Submit"
//         - Button: "Skip"
//       - Chat Prompt Footer
//         - Button: "Send"

const doc = {
  body: new Element('body'),
  documentElement: new Element('html'),
};
doc.documentElement.appendChild(doc.body);

const sidebar = new Element('div', { 'data-cascade-id': 'conv-1', class: 'sidebar' }, '', [
  new Element('a', { href: '/c/conv-1' }, 'Conversation 1')
]);

const oldCard = new Element('div', { class: 'card resolved' }, 'Yes, allow this time (Resolved)', [
  new Element('span', {}, 'Allowed by user')
]);

const pendingSubmitBtn = new Element('button', { class: 'btn-submit' }, 'Submit');
const pendingSkipBtn = new Element('button', { class: 'btn-skip' }, 'Skip');
const pendingRadio = new Element('input', { type: 'radio', name: 'choice' }, 'Yes, allow this time');

const pendingCard = new Element('div', { id: 'pending-card', class: 'approval-card' }, 'Yes, allow this time for delete', [
  pendingRadio,
  pendingSubmitBtn,
  pendingSkipBtn
]);

const chatArea = new Element('div', { class: 'chat-area' }, '', [
  oldCard,
  pendingCard,
  new Element('div', { class: 'prompt-footer' }, '', [
    new Element('button', { class: 'btn-send' }, 'Send')
  ])
]);

doc.body.appendChild(sidebar);
doc.body.appendChild(chatArea);

// The exact function under test from agy_notify.py
function findInnermostApprovalCard(doc) {
  const allButtons = Array.from(doc.body.querySelectorAll('button, [role="button"]'));
  const submitButtons = allButtons.filter(b => {
    const t = (b.innerText || b.textContent || '').trim().toLowerCase();
    return t === 'submit' || t.startsWith('submit');
  });
  const cards = [];
  for (const sBtn of submitButtons) {
    let parent = sBtn.parentElement;
    while (parent && parent !== doc.body && parent !== doc.documentElement) {
      if (parent.querySelector('[data-cascade-id]') || parent.closest('[data-cascade-id]')) {
        break;
      }
      const buttons = Array.from(parent.querySelectorAll('button, [role="button"]'));
      const skips = buttons.filter(b => {
        const t = (b.innerText || b.textContent || '').trim().toLowerCase();
        return t === 'skip' || t.startsWith('skip');
      });
      const submits = buttons.filter(b => {
        const t = (b.innerText || b.textContent || '').trim().toLowerCase();
        return t === 'submit' || t.startsWith('submit');
      });
      const pText = parent.innerText || parent.textContent || '';
      const hasAllow = pText.includes('Yes, allow this time') || pText.includes('Allow this time') || pText.includes('allow this time');
      if (skips.length === 1 && submits.length >= 1 && submits.length <= 2 && hasAllow) {
        const allowMatches = (pText.match(/allow this time/gi) || []).length;
        if (allowMatches <= 2) {
          cards.push({ card: parent, submitBtn: sBtn, skipBtn: skips[0] });
          break;
        }
      }
      parent = parent.parentElement;
    }
  }
  return cards.length ? cards[cards.length - 1] : null;
}

const match = findInnermostApprovalCard(doc);
if (!match) {
  console.error('FAILED: No card matched');
  process.exit(1);
}
if (match.card.attrs.id !== 'pending-card') {
  console.error('FAILED: Wrong card matched:', match.card.attrs);
  process.exit(1);
}
if (match.submitBtn !== pendingSubmitBtn) {
  console.error('FAILED: Wrong submit button matched');
  process.exit(1);
}
if (match.skipBtn !== pendingSkipBtn) {
  console.error('FAILED: Wrong skip button matched');
  process.exit(1);
}

console.log('SUCCESS: Innermost card matching perfectly verified in Node DOM fixture!');
