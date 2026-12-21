(() => {
  const paths = {
    "arrow-right": '<path d="M5 12h14M13 6l6 6-6 6"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    play: '<path d="m8 5 11 7-11 7z"/>',
    save: '<path d="M5 4h12l2 2v16H5zM8 4v6h8V4M8 17h8"/>',
    mail: '<rect x="3" y="5" width="18" height="14" rx="1"/><path d="m3 7 9 6 9-6"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="1"/><path d="M16 8V4H4v12h4"/>',
    refresh: '<path d="M20 7v5h-5M4 17v-5h5M6.1 8A7 7 0 0 1 19 7M17.9 16A7 7 0 0 1 5 17"/>',
    trash: '<path d="M4 7h16M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5"/>',
    logout: '<path d="M14 5V3H5v18h9v-2M10 12h11M17 8l4 4-4 4"/>',
    settings: '<path d="M4 6h10M18 6h2M4 12h2M10 12h10M4 18h7M15 18h5"/><circle cx="16" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="13" cy="18" r="2"/>',
    download: '<path d="M12 3v12M7 10l5 5 5-5M4 20h16"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    close: '<path d="m6 6 12 12M18 6 6 18"/>',
    user: '<circle cx="10" cy="8" r="4"/><path d="M3 21a7 7 0 0 1 14 0M19 8v6M16 11h6"/>',
    lock: '<rect x="5" y="10" width="14" height="11" rx="1"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>'
  };
  const icon = (name) => `<svg class="ui-icon" aria-hidden="true" focusable="false" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${paths[name] || paths["arrow-right"]}</svg>`;
  function iconFor(label) {
    const value = label.trim().toLocaleLowerCase("fr");
    if (/supprimer|retirer|révoquer|purge/.test(value)) return "trash";
    if (/déconnecter|quitter/.test(value)) return "logout";
    if (/réessayer|renvoyer|actualiser/.test(value)) return "refresh";
    if (/annuler|modifier/.test(value)) return "close";
    if (/copier/.test(value)) return "copy";
    if (/inviter|invitation unique|préparer l’invitation/.test(value)) return "user";
    if (/sauvegard|code de reprise/.test(value)) return "download";
    if (/clôturer/.test(value)) return "lock";
    if (/paramètre|réglage/.test(value)) return "settings";
    if (/confirmer|accepté|envoi confirmé/.test(value)) return "check";
    if (/envoyer|email|code/.test(value)) return "mail";
    if (/enregistrer et (continuer|voir|passer|terminer)|suivant/.test(value)) return "arrow-right";
    if (/enregistrer/.test(value)) return "save";
    if (/commencer/.test(value)) return "play";
    if (/créer|ajouter|autre personne/.test(value)) return "plus";
    return "arrow-right";
  }
  function decorate(root = document) {
    const actions = [];
    if (root.matches?.("button,.btn")) actions.push(root);
    root.querySelectorAll?.("button,.btn").forEach((item) => actions.push(item));
    actions.forEach((action) => {
      if (action.dataset.uiIcon === "none") return;
      const name = iconFor(action.textContent);
      if (action.dataset.uiIcon === name) return;
      action.querySelector(":scope > .ui-icon")?.remove();
      action.insertAdjacentHTML("afterbegin", icon(name));
      action.dataset.uiIcon = name;
      action.classList.add("ui-action");
    });
  }
  window.chartIcons = { icon, decorate };
  decorate();
  new MutationObserver((mutations) => mutations.forEach((mutation) => {
    if (mutation.type === "characterData") decorate(mutation.target.parentElement);
    mutation.addedNodes.forEach((node) => {
      if (node.nodeType === 1) decorate(node);
      else if (node.parentElement) decorate(node.parentElement);
    });
  })).observe(document.body, { childList: true, characterData: true, subtree: true });
})();
