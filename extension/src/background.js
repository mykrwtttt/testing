/* RedNote Lens — service worker.
 *
 * Deliberately thin: keyboard commands are forwarded to the active tab, the
 * defaults are seeded once, and the toolbar badge shows whether the current
 * tab has the overlay active. All heavy work happens in the content script or
 * the local bridge.
 */

const GLOBAL_KEY = 'rnl:defaults';
const INSTALL_FLAG = 'rnl:installedAt';

const COMMANDS = {
  'toggle-panel': 'toggle-panel',
  'toggle-edit': 'toggle-edit',
  'toggle-blur': 'toggle-blur',
  'toggle-captions': 'toggle-captions'
};

async function getActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab || null;
}

async function sendToTab(command) {
  const tab = await getActiveTab();
  if (!tab || !tab.id) return false;
  try {
    await chrome.tabs.sendMessage(tab.id, { type: 'rnl:command', command });
    return true;
  } catch (error) {
    // No content script on this page (chrome://, the Web Store, a PDF viewer).
    return false;
  }
}

async function setBadge(tabId, enabled) {
  if (!tabId) return;
  try {
    await chrome.action.setBadgeText({ tabId, text: enabled ? 'ON' : '' });
    await chrome.action.setBadgeBackgroundColor({ tabId, color: '#ff3b5c' });
  } catch (error) {
    /* tab may be gone */
  }
}

chrome.commands.onCommand.addListener((command) => {
  const mapped = COMMANDS[command];
  if (mapped) sendToTab(mapped);
});

chrome.runtime.onInstalled.addListener(async (details) => {
  const existing = await chrome.storage.local.get([GLOBAL_KEY, INSTALL_FLAG]);
  if (!existing[GLOBAL_KEY]) {
    await chrome.storage.local.set({
      [GLOBAL_KEY]: {
        settings: null, // null means "use the built-in defaults"
        updatedAt: Date.now()
      }
    });
  }
  if (!existing[INSTALL_FLAG]) {
    await chrome.storage.local.set({ [INSTALL_FLAG]: Date.now() });
    if (details.reason === 'install' && chrome.runtime.getURL) {
      chrome.tabs.create({ url: chrome.runtime.getURL('demo/index.html') });
    }
  }
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message) return false;
  if (message.type === 'rnl:settings-changed' && sender.tab && sender.tab.id) {
    setBadge(sender.tab.id, true);
    sendResponse({ ok: true });
    return false;
  }
  if (message.type === 'rnl:badge') {
    setBadge(sender.tab && sender.tab.id, !!message.enabled);
    sendResponse({ ok: true });
    return false;
  }
  if (message.type === 'rnl:open-demo') {
    chrome.tabs.create({ url: chrome.runtime.getURL('demo/index.html') });
    sendResponse({ ok: true });
    return false;
  }
  return false;
});

chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status === 'loading') {
    chrome.action.setBadgeText({ tabId, text: '' }).catch(() => {});
  }
});
