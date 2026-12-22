/* Shopify shop section: cart drawer, add-to-cart buttons and the product gallery. */
(function () {
  "use strict";

  var STORAGE_KEY = "cg_shop_cart_v1";
  var MARKET_NOTE_OFF = "Card payments are not active yet. Open a card to sign in and pay the seller directly with PayPal Goods and Services.";
  var MARKET_NOTE_ON = "Each card is paid to its seller with PayPal. You sign in at checkout.";
  var MEMBER_NOTE = "Only signed-in site members can buy cards. Sign in or join to buy.";

  function $(sel, root) { return (root || document).querySelector(sel); }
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
          key: String(item.key || ""),
          id: String(item.id || ""),
          title: item.title,
          price: Number(item.price) || 0,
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

        var actions = document.createElement("div");
        actions.className = "shop-cart-actions";
        var pay;
        if (entry.buy && market && member) {
          pay = document.createElement("a");
          pay.className = "btn primary btn-sm";
          pay.href = entry.buy;
          pay.textContent = "Pay with PayPal";
        } else {
          pay = document.createElement("a");
          pay.className = "btn btn-sm";
          pay.href = entry.url || "/shopify";
          pay.textContent = "Open card page";
        }
        actions.appendChild(pay);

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
      return sum + (Number(entry.price) || 0);
    }, 0);
    if (subtotal) subtotal.textContent = money(total);
    if (note) note.textContent = member ? (market ? MARKET_NOTE_ON : MARKET_NOTE_OFF) : MEMBER_NOTE;

    $all("[data-shop-cart-count]").forEach(function (badge) {
      badge.textContent = String(cart.length);
    });
    $all("[data-shop-checkout]").forEach(function (btn) {
      btn.disabled = cart.length === 0;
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
        key: key,
        id: id,
        title: btn.getAttribute("data-title") || "Card",
        price: isFinite(price) ? price : 0,
        photo: btn.getAttribute("data-photo") || "",
        url: btn.getAttribute("data-url") || "",
        buy: btn.getAttribute("data-buy") || ""
      });
      save();
    }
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
        window.location.href = "/login?next=/shopify";
        return;
      }
      var params = [];
      cart.forEach(function (entry) {
        params.push("item=" + encodeURIComponent(entry.key + ":" + entry.id));
      });
      window.location.href = "/shopify/checkout?" + params.join("&");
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
    }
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

  // Product page gallery: thumbnails, arrows that loop, and front/back pictures.
  (function setupGallery() {
    var gallery = $("[data-shop-gallery]");
    if (!gallery) return;
    var mainImg = gallery.querySelector("[data-gallery-img]");
    var thumbs = $all("[data-gallery-src]", gallery);
    if (!mainImg || !thumbs.length) return;
    var current = 0;

    function show(index) {
      current = ((index % thumbs.length) + thumbs.length) % thumbs.length;
      var thumb = thumbs[current];
      mainImg.src = thumb.getAttribute("data-gallery-src") || "";
      var alt = thumb.getAttribute("data-gallery-alt");
      if (alt) mainImg.alt = alt;
      thumbs.forEach(function (btn, i) {
        var active = i === current;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }

    thumbs.forEach(function (thumb, i) {
      thumb.addEventListener("click", function () { show(i); });
    });
    var prev = $("#shop-gallery-prev");
    var next = $("#shop-gallery-next");
    if (prev) prev.addEventListener("click", function () { show(current - 1); });
    if (next) next.addEventListener("click", function () { show(current + 1); });
  })();

  render();
  syncButtons();
})();
