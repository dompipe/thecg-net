/* Shopify shop section: cart drawer, add-to-cart buttons and the product gallery. */
(function () {
  "use strict";

  var STORAGE_KEY = "cg_shop_cart_v1";
  var MARKET_NOTE_OFF = "Card payments are not active yet. Open a card to sign in and pay the seller directly with PayPal Goods and Services.";
  var MARKET_NOTE_ON = "Each card is paid to its seller with PayPal. You sign in at checkout.";
  var MEMBER_NOTE = "Only signed-in site members can buy cards. Sign in or join to buy.";

  function $(sel, root) { return (root || document).querySelector(sel); }

  // Use the native phone share sheet when available; otherwise copy the
  // exact item URL so every card and Shopify item remains shareable.
  document.addEventListener("click", function (ev) {
    var button = ev.target && ev.target.closest
      ? ev.target.closest("[data-share-item]") : null;
    if (!button) return;
    ev.preventDefault();
    var path = button.getAttribute("data-share-url") || "";
    var url;
    try { url = new URL(path, window.location.href).href; }
    catch (err) { return; }
    var payload = {
      title: button.getAttribute("data-share-title") || "The CG Store",
      text: button.getAttribute("data-share-text") || "See this item on The Card Game.",
      url: url
    };
    var original = button.textContent;
    function copied() {
      button.textContent = "Link copied";
      button.setAttribute("aria-live", "polite");
      window.setTimeout(function () { button.textContent = original; }, 1800);
    }
    if (navigator.share) {
      navigator.share(payload).catch(function (err) {
        if (err && err.name === "AbortError") return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(url).then(copied).catch(function () {});
        }
      });
    } else if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(copied).catch(function () {
        window.prompt("Copy this item link:", url);
      });
    } else {
      window.prompt("Copy this item link:", url);
    }
  });
  function $all(sel, root) {
    return Array.prototype.slice.call((root || document).querySelectorAll(sel));
  }

  function readCart() {
    try {
      var raw = null;
      try { raw = window.localStorage.getItem(STORAGE_KEY); } catch (err) { raw = null; }
      var list = raw ? JSON.parse(raw) : [];
      if (!Array.isArray(list)) return [];
      return list.filter(function (item) {
        return item && typeof item.cart_id === "string" && item.cart_id
          && typeof item.title === "string";
      }).map(function (item) {
        return {
          cart_id: item.cart_id,
          kind: item.kind === "store" ? "store" : "card",
          key: String(item.key || ""),
          id: String(item.id || ""),
          number: String(item.number || ""),
          title: item.title,
          price: Number(item.price) || 0,
          qty: Math.max(1, Math.floor(Number(item.qty) || 1)),
          max: Math.max(0, Math.floor(Number(item.max) || 0)),
          photo: String(item.photo || ""),
          url: String(item.url || ""),
          buy: String(item.buy || "")
        };
      });
    } catch (err) {
      return [];
    }
  }

  var cart = readCart();

  function writeCart() {
    try { window.localStorage.setItem(STORAGE_KEY, JSON.stringify(cart)); } catch (err) {}
  }

  function money(value) { return "$" + (Number(value) || 0).toFixed(2); }

  function findItem(cartId) {
    for (var i = 0; i < cart.length; i += 1) {
      if (cart[i].cart_id === cartId) return cart[i];
    }
    return null;
  }

  function drawerEl() { return $("#shop-cart"); }

  function render() {
    var drawer = drawerEl();
    var items = $("[data-shop-cart-items]");
    var empty = $("[data-shop-cart-empty]");
    var subtotal = $("[data-shop-cart-subtotal]");
    var note = $("[data-shop-cart-note]");
    var market = !!(drawer && drawer.getAttribute("data-marketplace-ready") === "1");
    var member = !!(drawer && drawer.getAttribute("data-shop-member") === "1");

    if (items) {
      items.textContent = "";
      cart.forEach(function (entry) {
        var li = document.createElement("li");
        li.className = "shop-cart-item";

        if (entry.photo) {
          var img = document.createElement("img");
          img.src = entry.photo;
          img.alt = "";
          li.appendChild(img);
        }

        var info = document.createElement("div");
        info.className = "shop-cart-info";

        var title = document.createElement(entry.url ? "a" : "span");
        title.textContent = entry.title;
        if (entry.url) title.href = entry.url;
        info.appendChild(title);

        var price = document.createElement("span");
        price.className = "shop-price";
        price.textContent = money(entry.price);
        info.appendChild(price);

        if (entry.kind === "store") {
          if (entry.max > 0) {
            var stock = document.createElement("span");
            stock.className = "shop-cart-stock";
            stock.textContent = entry.max + " available";
            info.appendChild(stock);
          }
          var qtyWrap = document.createElement("div");
          qtyWrap.className = "shop-cart-qty";
          var qtyLabel = document.createElement("label");
          qtyLabel.className = "tiny";
          qtyLabel.textContent = "Qty";
          var qtyInput = document.createElement("input");
          qtyInput.type = "number";
          qtyInput.min = "1";
          // 0 = the stock count is not known here; Shopify checks it at checkout.
          qtyInput.max = String(entry.max > 0 ? entry.max : 1000);
          qtyInput.value = String(entry.qty);
          qtyInput.setAttribute("data-cart-qty", entry.cart_id);
          qtyInput.setAttribute("aria-label", "Amount of " + entry.title);
          qtyWrap.appendChild(qtyLabel);
          qtyWrap.appendChild(qtyInput);
          info.appendChild(qtyWrap);
        }

        var actions = document.createElement("div");
        actions.className = "shop-cart-actions";
        if (entry.kind !== "store") {
          var pay;
          if (entry.buy && market && member) {
            pay = document.createElement("a");
            pay.className = "btn primary btn-sm";
            pay.href = entry.buy;
            pay.textContent = "Pay with PayPal";
          } else {
            pay = document.createElement("a");
            pay.className = "btn btn-sm";
            pay.href = entry.url || "/cgstore";
            pay.textContent = "Open card page";
          }
          actions.appendChild(pay);
        }

        var remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn subtle btn-sm";
        remove.textContent = "Remove";
        remove.setAttribute("data-cart-remove", entry.cart_id);
        actions.appendChild(remove);
        info.appendChild(actions);
        li.appendChild(info);
        items.appendChild(li);
      });
    }

    if (empty) empty.hidden = cart.length > 0;
    var total = cart.reduce(function (sum, entry) {
      return sum + (Number(entry.price) || 0) * (Number(entry.qty) || 1);
    }, 0);
    if (subtotal) subtotal.textContent = money(total);
    if (note) note.textContent = member ? (market ? MARKET_NOTE_ON : MARKET_NOTE_OFF) : MEMBER_NOTE;

    var count = cart.reduce(function (sum, entry) {
      return sum + (Number(entry.qty) || 1);
    }, 0);
    var hasCards = cart.some(function (entry) { return entry.kind !== "store"; });
    var hasStore = cart.some(function (entry) { return entry.kind === "store"; });
    $all("[data-shop-cart-count]").forEach(function (badge) {
      badge.textContent = String(count);
    });
    $all("[data-shop-checkout]").forEach(function (btn) {
      btn.disabled = !hasCards;
      btn.hidden = !hasCards;
    });
    $all("[data-store-checkout]").forEach(function (btn) {
      // A mixed cart uses the single Checkout button, which sends the CG
      // cards through checkout first and then continues to Shopify.
      btn.disabled = !hasStore || hasCards;
      btn.hidden = !hasStore || hasCards;
    });
  }

  function syncButtons() {
    $all("[data-add-cart]").forEach(function (btn) {
      var key = btn.getAttribute("data-key") || "";
      var id = btn.getAttribute("data-id") || "";
      var inCart = !!findItem(key + ":" + id);
      btn.disabled = inCart;
      btn.classList.toggle("in-cart", inCart);
      btn.textContent = inCart ? "In cart" : "Add to cart";
    });
  }

  function save() {
    writeCart();
    render();
    syncButtons();
  }

  var lastFocus = null;
  var overlayEl = function () { return $(".shop-cart-overlay"); };

  function openDrawer(opener) {
    var drawer = drawerEl();
    if (!drawer) return;
    lastFocus = opener || document.activeElement;
    drawer.hidden = false;
    var overlay = overlayEl();
    if (overlay) overlay.hidden = false;
    document.body.classList.add("shop-cart-open");
    $all("[data-shop-cart-open]").forEach(function (btn) {
      btn.setAttribute("aria-expanded", "true");
    });
    var closeBtn = drawer.querySelector("[data-shop-cart-close]");
    if (closeBtn) closeBtn.focus();
  }

  function closeDrawer() {
    var drawer = drawerEl();
    if (!drawer || drawer.hidden) return;
    drawer.hidden = true;
    var overlay = overlayEl();
    if (overlay) overlay.hidden = true;
    document.body.classList.remove("shop-cart-open");
    $all("[data-shop-cart-open]").forEach(function (btn) {
      btn.setAttribute("aria-expanded", "false");
    });
    if (lastFocus && typeof lastFocus.focus === "function") lastFocus.focus();
  }

  function addFromButton(btn) {
    var key = btn.getAttribute("data-key") || "";
    var id = btn.getAttribute("data-id") || "";
    if (!key || !id) return;
    var cartId = key + ":" + id;
    if (!findItem(cartId)) {
      var price = Number(btn.getAttribute("data-price"));
      cart.push({
        cart_id: cartId,
        kind: "card",
        key: key,
        id: id,
        number: "",
        title: btn.getAttribute("data-title") || "Card",
        price: isFinite(price) ? price : 0,
        qty: 1,
        max: 0,
        photo: btn.getAttribute("data-photo") || "",
        url: btn.getAttribute("data-url") || "",
        buy: btn.getAttribute("data-buy") || ""
      });
      save();
    }
    openDrawer(btn);
  }

  function addFromStoreButton(btn) {
    var number = btn.getAttribute("data-number") || "";
    if (!number) return;
    var cartId = "store:" + number;
    var max = Math.max(0, Math.floor(Number(btn.getAttribute("data-max")) || 0));
    var box = btn.closest("form, .shop-store-buy-form");
    var qtyInput = box ? box.querySelector("input[type=number]") : null;
    var add = qtyInput ? Math.floor(Number(qtyInput.value) || 1) : 1;
    if (!isFinite(add) || add < 1) add = 1;
    if (max > 0) add = Math.min(add, max);
    var entry = findItem(cartId);
    if (entry) {
      var next = entry.qty + add;
      if (max > 0) next = Math.min(next, max);
      entry.qty = Math.max(1, next);
      if (max > 0) entry.max = max;
    } else {
      cart.push({
        cart_id: cartId,
        kind: "store",
        key: "",
        id: "",
        number: number,
        title: btn.getAttribute("data-title") || "CG Store item",
        price: Number(btn.getAttribute("data-price")) || 0,
        qty: Math.max(1, add),
        max: max,
        photo: btn.getAttribute("data-photo") || "",
        url: "",
        buy: ""
      });
    }
    save();
    openDrawer(btn);
  }

  document.addEventListener("click", function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;
    var addBtn = target.closest("[data-add-cart]");
    if (addBtn) {
      ev.preventDefault();
      addFromButton(addBtn);
      return;
    }
    var addStoreBtn = target.closest("[data-add-store]");
    if (addStoreBtn) {
      ev.preventDefault();
      addFromStoreButton(addStoreBtn);
      return;
    }
    var storeCheckoutBtn = target.closest("[data-store-checkout]");
    if (storeCheckoutBtn) {
      ev.preventDefault();
      if (!cart.length) return;
      var storeDrawer = drawerEl();
      if (!storeDrawer || storeDrawer.getAttribute("data-shop-member") !== "1") {
        window.location.href = "/login?next=/cgstore";
        return;
      }
      var storeParams = [];
      cart.forEach(function (entry) {
        if (entry.kind === "store") {
          storeParams.push("line=" + encodeURIComponent(entry.number + ":" + entry.qty));
        }
      });
      if (!storeParams.length) return;
      var storeUrl = "/cgstore/store/cart?" + storeParams.join("&");
      if (window.CGTurnstile) { window.CGTurnstile.go(storeUrl); return; }
      window.location.href = storeUrl;
      return;
    }
    var openBtn = target.closest("[data-shop-cart-open]");
    if (openBtn) {
      ev.preventDefault();
      openDrawer(openBtn);
      return;
    }
    var checkoutBtn = target.closest("[data-shop-checkout]");
    if (checkoutBtn) {
      ev.preventDefault();
      if (!cart.length) return;
      var drawer = drawerEl();
      if (!drawer || drawer.getAttribute("data-shop-member") !== "1") {
        window.location.href = "/login?next=/cgstore";
        return;
      }
      var params = [];
      cart.forEach(function (entry) {
        if (entry.kind === "store") {
          if (entry.number) {
            params.push("line=" + encodeURIComponent(entry.number + ":" + entry.qty));
          }
        } else if (entry.key && entry.id) {
          params.push("item=" + encodeURIComponent(entry.key + ":" + entry.id));
        }
      });
      if (!params.length) return;
      window.location.href = "/cgstore/checkout/proxy?" + params.join("&");
      return;
    }
    var closeBtn = target.closest("[data-shop-cart-close]");
    if (closeBtn) {
      ev.preventDefault();
      closeDrawer();
      return;
    }
    var removeBtn = target.closest("[data-cart-remove]");
    if (removeBtn) {
      ev.preventDefault();
      var cartId = removeBtn.getAttribute("data-cart-remove");
      cart = cart.filter(function (entry) { return entry.cart_id !== cartId; });
      save();
      if (removeBtn.hasAttribute("data-checkout-remove")) {
        var remaining = cart.filter(function (entry) {
          return entry.kind !== "store" && entry.key && entry.id;
        }).map(function (entry) {
          return "item=" + encodeURIComponent(entry.key + ":" + entry.id);
        });
        window.location.href = "/cgstore/checkout" + (remaining.length ? "?" + remaining.join("&") : "");
      }
    }
  });

  document.addEventListener("change", function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;
    var input = target.closest("[data-cart-qty]");
    if (!input) return;
    var entry = findItem(input.getAttribute("data-cart-qty"));
    if (!entry) return;
    var qty = Math.floor(Number(input.value) || 1);
    if (!isFinite(qty) || qty < 1) qty = 1;
    if (entry.max > 0 && qty > entry.max) qty = entry.max;
    entry.qty = qty;
    save();
  });

  document.addEventListener("keydown", function (ev) {
    var drawer = drawerEl();
    if (!drawer || drawer.hidden) return;
    if (ev.key === "Escape") {
      ev.preventDefault();
      closeDrawer();
      return;
    }
    if (ev.key === "Tab") {
      var focusables = $all("a[href], button:not([disabled]), input, select, textarea", drawer);
      if (!focusables.length) return;
      var first = focusables[0];
      var last = focusables[focusables.length - 1];
      if (ev.shiftKey && document.activeElement === first) {
        ev.preventDefault();
        last.focus();
      } else if (!ev.shiftKey && document.activeElement === last) {
        ev.preventDefault();
        first.focus();
      }
    }
  });

  // CG Store pictures: small cropped files, one with inner guides and one
  // without. Front and back can be turned over on each store card and on the
  // product page.
  function shopGuidesOn() {
    return document.body.classList.contains("inner-guides-on");
  }

  // Preload the picture files with and without inner guides for each shown
  // card, so the guide switch and the front/back flip change at once.
  var preloadedShopPictures = {};
  function preloadShopPicture(url) {
    if (!url || preloadedShopPictures[url]) return;
    preloadedShopPictures[url] = true;
    var img = new Image();
    img.decoding = "async";
    img.src = url;
  }
  function preloadShopImage(img) {
    if (!img || (img.closest && img.closest("[hidden]"))) return;
    if (img.hasAttribute("data-shop-flip-img")) {
      ["front", "back"].forEach(function (side) {
        preloadShopPicture(img.getAttribute("data-" + side + "-plain"));
        preloadShopPicture(img.getAttribute("data-" + side + "-guides"));
      });
      return;
    }
    preloadShopPicture(img.getAttribute("data-crop-plain"));
    preloadShopPicture(img.getAttribute("data-crop-guides"));
  }
  function preloadShopPictures() {
    $all("img[data-shop-flip-img], img[data-crop-plain][data-crop-guides]").forEach(preloadShopImage);
  }

  function applyShopImage(img) {
    var on = shopGuidesOn();
    if (img.hasAttribute("data-shop-flip-img")) {
      var side = img.getAttribute("data-side") || "front";
      var plain = img.getAttribute("data-" + side + "-plain");
      var guides = img.getAttribute("data-" + side + "-guides");
      var chosen = on ? (guides || plain) : (plain || guides);
      if (chosen && img.getAttribute("src") !== chosen) img.setAttribute("src", chosen);
      var title = img.getAttribute("data-title") || "";
      img.alt = (title ? title + " " : "") + side + " card picture";
      return;
    }
    var p = img.getAttribute("data-crop-plain");
    var g = img.getAttribute("data-crop-guides");
    if (p || g) {
      var next = on ? (g || p) : (p || g);
      if (next && img.getAttribute("src") !== next) img.setAttribute("src", next);
    }
  }

  function syncShopImages() {
    $all("img[data-shop-flip-img], img[data-crop-plain][data-crop-guides]").forEach(applyShopImage);
  }

  var refreshGallery = function () {};

  // Product page gallery: thumbnails, arrows that loop, and front/back pictures.
  (function setupGallery() {
    var gallery = $("[data-shop-gallery]");
    if (!gallery) return;
    var mainImg = gallery.querySelector("[data-gallery-img]");
    var thumbs = $all("[data-gallery-src]", gallery);
    if (!mainImg || !thumbs.length) return;
    var current = 0;
    var flipBtn = $("[data-gallery-flip]", gallery) || $("[data-gallery-flip]");

    function show(index) {
      current = ((index % thumbs.length) + thumbs.length) % thumbs.length;
      var thumb = thumbs[current];
      var on = shopGuidesOn();
      var src = on ? thumb.getAttribute("data-gallery-guides") : thumb.getAttribute("data-gallery-plain");
      if (!src) src = thumb.getAttribute("data-gallery-src") || "";
      if (mainImg.getAttribute("src") !== src) mainImg.setAttribute("src", src);
      var alt = thumb.getAttribute("data-gallery-alt");
      if (alt) mainImg.alt = alt;
      thumbs.forEach(function (btn, i) {
        var active = i === current;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      });
      if (flipBtn) {
        var back = current > 0;
        flipBtn.textContent = back ? "Show front" : "Show back";
        flipBtn.setAttribute("aria-pressed", back ? "true" : "false");
      }
    }
    refreshGallery = function () { show(current); };
    thumbs.forEach(function (thumb, i) {
      thumb.addEventListener("click", function () { show(i); });
    });
    var prev = $("#shop-gallery-prev");
    var next = $("#shop-gallery-next");
    if (prev) prev.addEventListener("click", function () { show(current - 1); });
    if (next) next.addEventListener("click", function () { show(current + 1); });
    if (flipBtn) flipBtn.addEventListener("click", function () { show(current + 1); });
    show(current);
    preloadShopPictures();
  })();

  // Inner guides switch: swaps each picture between its guide and plain crop.
  (function setupShopGuides() {
    var buttons = $all(".inner-guides-toggle");
    if (!buttons.length) return;
    document.body.classList.add("inner-guides-on");
    function sync() {
      var on = shopGuidesOn();
      buttons.forEach(function (button) {
        button.setAttribute("aria-pressed", on ? "true" : "false");
        button.textContent = on ? "Hide inner guides" : "Show inner guides";
      });
      syncShopImages();
      refreshGallery();
      preloadShopPictures();
    }
    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        document.body.classList.toggle("inner-guides-on");
        sync();
      });
    });
    sync();
  })();

  // Store cards: turn each card over between its front and back pictures.
  $all("[data-shop-flip]").forEach(function (button) {
    button.addEventListener("click", function () {
      var card = button.closest ? button.closest(".shop-product-card") : null;
      var img = card ? card.querySelector("img[data-shop-flip-img]") : null;
      if (!img || !img.getAttribute("data-back-guides")) return;
      var back = img.getAttribute("data-side") !== "back";
      img.setAttribute("data-side", back ? "back" : "front");
      applyShopImage(img);
      button.textContent = back ? "Show front" : "Show back";
      button.setAttribute("aria-pressed", back ? "true" : "false");
    });
  });

  // CG Store grids: show 16 cards at a time. "Load more" adds the next 16 below.
  var SHOP_PAGE = 16;
  $all("[data-shop-load-more]").forEach(function (button) {
    var grid = document.getElementById(button.getAttribute("data-shop-load-more") || "");
    if (!grid) { button.hidden = true; return; }
    var items = $all(".shop-paged", grid);
    var shown = Math.min(SHOP_PAGE, items.length);
    function renderMore() {
      items.forEach(function (item, index) { item.hidden = index >= shown; });
      button.hidden = shown >= items.length;
      preloadShopPictures();
    }
    function showNext() {
      if (shown >= items.length) return;
      shown = Math.min(items.length, shown + SHOP_PAGE);
      renderMore();
    }
    button.addEventListener("click", showNext);
    renderMore();
    // CG Store grid: add the next 16 cards by itself when the button comes near.
    if (button.hasAttribute("data-shop-auto-load") && "IntersectionObserver" in window) {
      var watcher = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          watcher.unobserve(button);
          showNext();
          if (shown < items.length) watcher.observe(button);
        });
      }, { rootMargin: "600px 0px" });
      watcher.observe(button);
    }
  });

  render();
  syncButtons();
})();
