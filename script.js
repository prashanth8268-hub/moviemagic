/* ==========================================================================
   Movie Magic — Frontend Interactive Application Logic
   Connects every page cleanly to Flask REST APIs with zero hardcoded data.
   ========================================================================== */

(function () {
  "use strict";

  const CITY_KEY = "movie_magic_city";
  const CONV_FEE_PER_SEAT = 28;
  const GST_RATE = 0.18;

  const esc = (str) =>
    String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const fmtINR = (val) =>
    `₹${Number(val || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  const fmtDateShort = (iso) => {
    const d = new Date(`${iso}T00:00:00`);
    if (Number.isNaN(d.getTime())) return { day: "", num: iso, mon: "" };
    return {
      day: d.toLocaleDateString("en-US", { weekday: "short" }),
      num: String(d.getDate()).padStart(2, "0"),
      mon: d.toLocaleDateString("en-US", { month: "short" }),
    };
  };

  function toast(message, type = "info") {
    const container = document.getElementById("toastContainer");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 220);
    }, 3600);
  }

  async function api(url, options = {}) {
    const cfg = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      credentials: "same-origin",
      ...options,
    };
    const res = await fetch(url, cfg);
    let data = {};
    try {
      data = await res.json();
    } catch (_) {
      data = {};
    }
    if (!res.ok) {
      const err = new Error(data.error || `Request failed (${res.status})`);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function getSavedCity() {
    return localStorage.getItem(CITY_KEY) || "all";
  }

  function openModal(id) {
    const el = document.getElementById(id);
    if (el) el.hidden = false;
  }

  function closeModal(id) {
    const el = document.getElementById(id);
    if (el) el.hidden = true;
  }

  /* ---------- Global Navigation, City, Cloud Modal ---------- */
  function initGlobalChrome() {
    // Mobile nav toggle
    const mobBtn = document.getElementById("mobileMenuBtn");
    const navLinks = document.getElementById("navLinks");
    if (mobBtn && navLinks) {
      mobBtn.addEventListener("click", () => navLinks.classList.toggle("open"));
    }

    // User dropdown
    const userBtn = document.getElementById("userMenuBtn");
    const dropdown = document.getElementById("userDropdown");
    if (userBtn && dropdown) {
      userBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const isOpen = dropdown.classList.toggle("open");
        userBtn.setAttribute("aria-expanded", String(isOpen));
      });
      document.addEventListener("click", () => dropdown.classList.remove("open"));
    }

    // Logout
    const logoutBtn = document.getElementById("logoutBtn");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        try {
          await api("/api/auth/logout", { method: "POST" });
          window.location.href = "/";
        } catch (err) {
          toast(err.message, "error");
        }
      });
    }

    // Global city selector persistence
    const citySel = document.getElementById("globalCitySelect");
    if (citySel) {
      citySel.value = getSavedCity();
      citySel.addEventListener("change", () => {
        localStorage.setItem(CITY_KEY, citySel.value);
        window.dispatchEvent(new CustomEvent("mm:citychange", { detail: citySel.value }));
      });
    }

    // Modal close handlers
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bg) => {
      bg.addEventListener("click", (e) => {
        if (e.target === bg) bg.hidden = true;
      });
    });

    // Cloud status diagnostics modal
    const showCloudStatus = async () => {
      openModal("cloudModal");
      const body = document.getElementById("cloudModalBody");
      body.innerHTML = `<div class="loading-state">Checking cloud health &amp; DynamoDB connectivity...</div>`;
      try {
        const h = await api("/api/health");
        const tablesHtml = Object.entries(h.configured_tables || {})
          .map(([k, name]) => {
            const st = h.table_statuses?.[k] || (h.mode === "demo" ? "LOCAL_JSON" : "UNKNOWN");
            return `<div class="aws-kv"><span>${esc(k.toUpperCase())}</span><span class="mono">${esc(name)} <em class="muted">(${esc(st)})</em></span></div>`;
          })
          .join("");
        const countsHtml = Object.entries(h.counts || {})
          .map(([k, v]) => `<div class="aws-kv"><span>${esc(k)}</span><strong class="mono">${v}</strong></div>`)
          .join("");
        body.innerHTML = `
          <div class="aws-kv"><span>Active Mode</span><strong class="mono">${esc(h.mode.toUpperCase())}</strong></div>
          <div class="aws-kv"><span>Storage Engine</span><span>${esc(h.storage_engine)}</span></div>
          <div class="aws-kv"><span>AWS Region</span><span class="mono">${esc(h.aws_region)}</span></div>
          <div class="aws-kv"><span>SNS Dispatch</span><span class="mono">${esc(h.sns_mode.toUpperCase())}</span></div>
          <div class="aws-kv"><span>SNS Topic ARN</span><span class="mono small">${esc(h.sns_topic_arn)}</span></div>
          ${h.mode_note ? `<div class="aws-kv"><span>Note</span><span class="muted small">${esc(h.mode_note)}</span></div>` : ""}
          <h4 class="mt-4 mb-3">DynamoDB Tables Schema</h4>
          ${tablesHtml}
          <h4 class="mt-4 mb-3">Record Counts</h4>
          ${countsHtml}
        `;
      } catch (err) {
        body.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
      }
    };
    document.getElementById("cloudStatusBtn")?.addEventListener("click", showCloudStatus);
    document.getElementById("footerCloudBtn")?.addEventListener("click", showCloudStatus);
  }

  /* ---------- Movie Card Builder ---------- */
  function renderMovieCard(m) {
    const isSoon = m.status === "coming_soon";
    return `
      <article class="movie-card">
        <a href="/movies/${encodeURIComponent(m.movie_id)}" class="poster-box">
          <img src="${esc(m.poster_url)}" alt="${esc(m.title)} poster" loading="lazy" />
          <span class="poster-cert">${esc(m.certificate)}</span>
          <span class="poster-rating">&#9733; ${Number(m.rating || 0).toFixed(1)}</span>
        </a>
        <div class="movie-card-body">
          <h3><a href="/movies/${encodeURIComponent(m.movie_id)}">${esc(m.title)}</a></h3>
          <div class="movie-meta-line">${esc((m.genres || []).slice(0, 2).join(" • "))} &bull; ${esc(m.language)} &bull; ${m.duration_min}m</div>
          <div class="movie-formats">
            ${(m.formats || []).slice(0, 3).map((f) => `<span class="fmt-tag">${esc(f)}</span>`).join("")}
          </div>
          <div class="movie-card-foot">
            <span class="shows-count">${isSoon ? esc(m.release_date) : `${m.upcoming_shows || 0} shows`}</span>
            <a href="/movies/${encodeURIComponent(m.movie_id)}" class="btn ${isSoon ? "btn-glass" : "btn-primary"} btn-sm">
              ${isSoon ? "Details" : "Book Now"}
            </a>
          </div>
        </div>
      </article>
    `;
  }

  /* ---------- Page 1: Home ---------- */
  function initHomePage() {
    const searchInput = document.getElementById("movieSearch");
    const clearBtn = document.getElementById("clearSearchBtn");
    const genreSel = document.getElementById("genreFilter");
    const langSel = document.getElementById("languageFilter");
    const fmtSel = document.getElementById("formatFilter");
    const sortSel = document.getElementById("sortFilter");
    const nowGrid = document.getElementById("nowShowingGrid");
    const soonGrid = document.getElementById("comingSoonGrid");
    const countChip = document.getElementById("nowShowingCount");
    const subtitle = document.getElementById("showingSubtitle");
    const pillsWrap = document.getElementById("genrePills");
    const spotlightWrap = document.getElementById("heroSpotlight");

    let facetsLoaded = false;
    let debounceTimer = null;

    async function loadMovies() {
      const city = getSavedCity();
      const params = new URLSearchParams();
      if (searchInput.value.trim()) params.set("q", searchInput.value.trim());
      if (city && city !== "all") params.set("city", city);
      if (genreSel.value !== "all") params.set("genre", genreSel.value);
      if (langSel.value !== "all") params.set("language", langSel.value);
      if (fmtSel.value !== "all") params.set("format", fmtSel.value);
      params.set("sort", sortSel.value);

      subtitle.textContent =
        city && city !== "all" ? `Live showtimes available in ${city}` : "Handpicked shows across all cities";

      try {
        const data = await api(`/api/movies?${params.toString()}`);
        if (!facetsLoaded && data.facets) {
          facetsLoaded = true;
          data.facets.genres.forEach((g) => genreSel.add(new Option(g, g)));
          data.facets.languages.forEach((l) => langSel.add(new Option(l, l)));
          data.facets.formats.forEach((f) => fmtSel.add(new Option(f, f)));
          pillsWrap.innerHTML = ["all", ...data.facets.genres.slice(0, 5)]
            .map(
              (g) =>
                `<button type="button" class="pill-btn ${g === "all" ? "active" : ""}" data-genre="${esc(g)}">${g === "all" ? "All" : esc(g)}</button>`
            )
            .join("");
          pillsWrap.querySelectorAll(".pill-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
              genreSel.value = btn.dataset.genre;
              pillsWrap.querySelectorAll(".pill-btn").forEach((b) => b.classList.toggle("active", b === btn));
              loadMovies();
            });
          });
        }

        const nowShowing = data.movies.filter((m) => m.status === "now_showing");
        const comingSoon = data.movies.filter((m) => m.status === "coming_soon");

        countChip.textContent = nowShowing.length;
        if (nowShowing.length) {
          nowGrid.innerHTML = nowShowing.map(renderMovieCard).join("");
        } else {
          nowGrid.innerHTML = `<div class="empty-state card-glass" style="grid-column:1/-1;"><h3>No matching movies found</h3><p class="muted">Try clearing your filters or switching to All Cities.</p></div>`;
        }

        if (comingSoon.length) {
          soonGrid.innerHTML = comingSoon.map(renderMovieCard).join("");
          document.getElementById("comingSoon").hidden = false;
        } else if (!searchInput.value && genreSel.value === "all" && langSel.value === "all" && fmtSel.value === "all") {
          document.getElementById("comingSoon").hidden = true;
        } else {
          soonGrid.innerHTML = `<p class="muted">No upcoming titles match your current filters.</p>`;
        }

        if (spotlightWrap && !spotlightWrap.dataset.ready) {
          const feat = nowShowing.find((m) => m.featured) || nowShowing[0];
          if (feat) {
            spotlightWrap.dataset.ready = "1";
            spotlightWrap.innerHTML = `
              <div class="spotlight-card">
                <img src="${esc(feat.poster_url)}" alt="${esc(feat.title)}" />
                <div class="spotlight-overlay">
                  <span class="spotlight-pill">FEATURED</span>
                  <h3>${esc(feat.title)}</h3>
                  <p>&#9733; ${Number(feat.rating).toFixed(1)} &bull; ${esc((feat.genres || []).join(", "))}</p>
                  <a href="/movies/${encodeURIComponent(feat.movie_id)}" class="btn btn-primary btn-sm btn-block">Book Tickets</a>
                </div>
              </div>
            `;
          }
        }
      } catch (err) {
        nowGrid.innerHTML = `<div class="form-error" style="grid-column:1/-1;">${esc(err.message)}</div>`;
      }
    }

    searchInput.addEventListener("input", () => {
      clearBtn.hidden = !searchInput.value;
      clearTimeout(debounceTimer);
      debounceTimer = setTimeout(loadMovies, 220);
    });
    clearBtn.addEventListener("click", () => {
      searchInput.value = "";
      clearBtn.hidden = true;
      loadMovies();
    });
    [genreSel, langSel, fmtSel, sortSel].forEach((sel) => sel.addEventListener("change", () => {
      if (sel === genreSel) {
        pillsWrap.querySelectorAll(".pill-btn").forEach((b) => b.classList.toggle("active", b.dataset.genre === genreSel.value));
      }
      loadMovies();
    }));
    window.addEventListener("mm:citychange", loadMovies);

    // Promo copy buttons
    document.querySelectorAll(".promo-copy").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = btn.dataset.code;
        try {
          await navigator.clipboard.writeText(code);
          toast(`Promo code ${code} copied to clipboard!`, "success");
        } catch (_) {
          toast(`Use promo code ${code} during checkout.`, "info");
        }
      });
    });

    loadMovies();
  }

  /* ---------- Page 2: Movie Detail & Showtimes ---------- */
  function initMovieDetail(movieId, status) {
    if (status === "coming_soon") return;

    const dateStrip = document.getElementById("dateStrip");
    const citySel = document.getElementById("detailCitySelect");
    const fmtSel = document.getElementById("detailFormatSelect");
    const listWrap = document.getElementById("theatreShowtimesList");

    let selectedDate = "";
    citySel.value = getSavedCity();

    async function loadShows() {
      const params = new URLSearchParams();
      if (citySel.value && citySel.value !== "all") params.set("city", citySel.value);
      if (selectedDate) params.set("date", selectedDate);
      if (fmtSel.value !== "all") params.set("format", fmtSel.value);

      listWrap.innerHTML = `<div class="loading-state">Loading live showtimes...</div>`;
      try {
        const data = await api(`/api/movies/${encodeURIComponent(movieId)}/shows?${params.toString()}`);
        selectedDate = data.selected_date || "";

        if (data.available_dates.length) {
          dateStrip.innerHTML = data.available_dates
            .map((iso) => {
              const p = fmtDateShort(iso);
              return `
                <button type="button" class="date-chip ${iso === selectedDate ? "active" : ""}" data-date="${esc(iso)}">
                  <small>${esc(p.day)}</small>
                  <strong>${esc(p.num)}</strong>
                  <small>${esc(p.mon)}</small>
                </button>
              `;
            })
            .join("");
          dateStrip.querySelectorAll(".date-chip").forEach((chip) => {
            chip.addEventListener("click", () => {
              selectedDate = chip.dataset.date;
              loadShows();
            });
          });
        } else {
          dateStrip.innerHTML = "";
        }

        if (!data.theatres.length) {
          listWrap.innerHTML = `<div class="empty-state card-glass"><h3>No shows available</h3><p class="muted">Try choosing another city, date, or format.</p></div>`;
          return;
        }

        listWrap.innerHTML = data.theatres
          .map(({ theatre, shows }) => `
            <div class="theatre-card">
              <div>
                <h3>${esc(theatre.name)}</h3>
                <p class="muted small">${esc(theatre.area)}, ${esc(theatre.city)}</p>
                <div class="theatre-amenities">
                  ${(theatre.amenities || []).map((a) => `<span class="amenity-tag">${esc(a)}</span>`).join("")}
                </div>
              </div>
              <div class="show-pills">
                ${shows
                  .map(
                    (s) => `
                  <a href="/book/${encodeURIComponent(s.show_id)}" class="show-pill ${esc(s.availability_level)}">
                    <strong>${esc(s.show_time)}</strong>
                    <small>${esc(s.format)} &bull; from ₹${s.min_price}</small>
                    <small>${s.available_seats} left</small>
                  </a>
                `
                  )
                  .join("")}
              </div>
            </div>
          `)
          .join("");
      } catch (err) {
        listWrap.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
      }
    }

    citySel.addEventListener("change", () => {
      localStorage.setItem(CITY_KEY, citySel.value);
      const gSel = document.getElementById("globalCitySelect");
      if (gSel) gSel.value = citySel.value;
      selectedDate = "";
      loadShows();
    });
    fmtSel.addEventListener("change", loadShows);
    window.addEventListener("mm:citychange", (e) => {
      citySel.value = e.detail;
      selectedDate = "";
      loadShows();
    });

    loadShows();
  }

  /* ---------- Page 3: Interactive Seat Selection ---------- */
  function initSeatSelection(showId) {
    const mapWrap = document.getElementById("seatMapContainer");
    const chipsWrap = document.getElementById("selectedSeatsChips");
    const countLabel = document.getElementById("selectedCountLabel");
    const subtotalEl = document.getElementById("priceSubtotal");
    const feeEl = document.getElementById("priceFee");
    const taxEl = document.getElementById("priceTax");
    const discRow = document.getElementById("discountRow");
    const discCodeTag = document.getElementById("discountCodeTag");
    const discEl = document.getElementById("priceDiscount");
    const totalEl = document.getElementById("priceTotal");
    const promoInput = document.getElementById("promoInput");
    const promoBtn = document.getElementById("applyPromoBtn");
    const promoFeedback = document.getElementById("promoFeedback");
    const confirmBtn = document.getElementById("confirmBookingBtn");
    const isAuthenticated = document.body.dataset.authenticated === "true";

    let seatMeta = {};
    let maxSeats = 10;
    let selected = new Set();
    let appliedPromo = null;
    let appliedDiscount = 0;

    function recalc() {
      const codes = Array.from(selected).sort();
      countLabel.textContent = `${codes.length} / ${maxSeats}`;
      if (!codes.length) {
        chipsWrap.innerHTML = `<span class="muted small">Tap seats on the map to begin.</span>`;
        confirmBtn.disabled = true;
        appliedPromo = null;
        appliedDiscount = 0;
        discRow.hidden = true;
        promoFeedback.textContent = "";
      } else {
        chipsWrap.innerHTML = codes
          .map((c) => `<span class="seat-chip">${esc(c)} (₹${seatMeta[c].price})</span>`)
          .join("");
        confirmBtn.disabled = false;
      }

      const subtotal = codes.reduce((sum, c) => sum + Number(seatMeta[c]?.price || 0), 0);
      const fee = codes.length * CONV_FEE_PER_SEAT;
      const tax = Math.round(fee * GST_RATE * 100) / 100;
      const discount = appliedPromo ? Math.min(appliedDiscount, subtotal) : 0;
      const total = Math.max(0, subtotal + fee + tax - discount);

      subtotalEl.textContent = fmtINR(subtotal);
      feeEl.textContent = fmtINR(fee);
      taxEl.textContent = fmtINR(tax);
      totalEl.textContent = fmtINR(total);
      if (appliedPromo && discount > 0) {
        discRow.hidden = false;
        discCodeTag.textContent = appliedPromo;
        discEl.textContent = `-${fmtINR(discount)}`;
      } else {
        discRow.hidden = true;
      }
    }

    async function loadSeatMap() {
      mapWrap.innerHTML = `<div class="loading-state">Loading live auditorium seat map...</div>`;
      try {
        const data = await api(`/api/shows/${encodeURIComponent(showId)}`);
        maxSeats = data.max_seats || 10;
        seatMeta = {};
        let lastTier = "";
        const html = [];
        data.seat_map.rows.forEach((row) => {
          if (row.tier !== lastTier) {
            lastTier = row.tier;
            html.push(
              `<div class="tier-divider"><span>${esc(row.tier)}</span><span class="mono">₹${row.price}</span></div>`
            );
          }
          const seatsHtml = row.seats
            .map((seat) => {
              seatMeta[seat.code] = seat;
              const isSelected = selected.has(seat.code) && !seat.booked;
              if (seat.booked) selected.delete(seat.code);
              return `
                <button type="button"
                  class="seat-btn tier-${esc(seat.tier)} ${seat.booked ? "booked" : ""} ${isSelected ? "selected" : ""}"
                  data-code="${esc(seat.code)}"
                  ${seat.booked ? "disabled" : ""}
                  title="${esc(seat.code)} — ${esc(seat.tier)} (₹${seat.price})">
                  ${seat.number}
                </button>
                ${seat.aisle_after ? `<span class="aisle-gap"></span>` : ""}
              `;
            })
            .join("");
          html.push(`<div class="seat-row"><span class="row-label">${esc(row.row)}</span>${seatsHtml}<span class="row-label">${esc(row.row)}</span></div>`);
        });
        mapWrap.innerHTML = html.join("");

        mapWrap.querySelectorAll(".seat-btn:not(:disabled)").forEach((btn) => {
          btn.addEventListener("click", () => {
            const code = btn.dataset.code;
            if (selected.has(code)) {
              selected.delete(code);
              btn.classList.remove("selected");
            } else {
              if (selected.size >= maxSeats) {
                toast(`Maximum ${maxSeats} seats allowed per booking.`, "error");
                return;
              }
              selected.add(code);
              btn.classList.add("selected");
            }
            // Clear stale promo if subtotal changes below threshold
            appliedPromo = null;
            appliedDiscount = 0;
            promoFeedback.textContent = "";
            recalc();
          });
        });

        const availPill = document.getElementById("availPill");
        if (availPill && data.show) {
          availPill.textContent = `${data.show.available_seats} seats available (${data.show.availability_label})`;
          availPill.className = `availability-pill level-${data.show.availability_level}`;
        }
        recalc();
      } catch (err) {
        mapWrap.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
      }
    }

    promoBtn.addEventListener("click", async () => {
      const code = promoInput.value.trim();
      const subtotal = Array.from(selected).reduce((s, c) => s + Number(seatMeta[c]?.price || 0), 0);
      if (!code || subtotal <= 0) {
        promoFeedback.className = "promo-feedback err";
        promoFeedback.textContent = "Select seats first and enter a promo code.";
        return;
      }
      try {
        const res = await api("/api/promo/validate", {
          method: "POST",
          body: JSON.stringify({ code, subtotal }),
        });
        appliedPromo = res.code;
        appliedDiscount = res.discount;
        promoFeedback.className = "promo-feedback ok";
        promoFeedback.textContent = res.message;
        toast(res.message, "success");
        recalc();
      } catch (err) {
        appliedPromo = null;
        appliedDiscount = 0;
        promoFeedback.className = "promo-feedback err";
        promoFeedback.textContent = err.message;
        recalc();
      }
    });

    confirmBtn.addEventListener("click", async () => {
      if (!isAuthenticated) {
        window.location.href = `/auth?next=${encodeURIComponent(window.location.pathname)}`;
        return;
      }
      if (!selected.size) return;
      const paymentMethod = document.querySelector('input[name="paymentMethod"]:checked')?.value || "UPI";
      confirmBtn.disabled = true;
      confirmBtn.textContent = "Locking Seats & Confirming...";
      try {
        const res = await api("/api/bookings", {
          method: "POST",
          body: JSON.stringify({
            show_id: showId,
            seats: Array.from(selected),
            promo_code: appliedPromo,
            payment_method: paymentMethod,
          }),
        });
        toast("Booking confirmed! Redirecting to your e-ticket...", "success");
        window.location.href = `/ticket/${encodeURIComponent(res.booking.booking_id)}`;
      } catch (err) {
        toast(err.message, "error");
        confirmBtn.textContent = "Confirm & Book Tickets";
        if (err.status === 409) {
          await loadSeatMap();
        } else {
          confirmBtn.disabled = false;
        }
      }
    });

    loadSeatMap();
  }

  /* ---------- Page 4: Digital Ticket ---------- */
  function initTicketPage() {
    const cancelBtn = document.getElementById("cancelTicketBtn");
    if (!cancelBtn) return;
    cancelBtn.addEventListener("click", async () => {
      const bookingId = cancelBtn.dataset.bookingId;
      if (!confirm(`Cancel booking ${bookingId}? Your seats will be released and an SNS cancellation alert will be sent.`)) {
        return;
      }
      cancelBtn.disabled = true;
      cancelBtn.textContent = "Cancelling...";
      try {
        await api(`/api/bookings/${encodeURIComponent(bookingId)}/cancel`, { method: "POST" });
        toast("Booking cancelled and seats released.", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message, "error");
        cancelBtn.disabled = false;
        cancelBtn.textContent = "Cancel Booking";
      }
    });
  }

  /* ---------- Shared Tabs ---------- */
  function wireTabs(containerSelector = document) {
    containerSelector.querySelectorAll(".tabs-bar .tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        const bar = btn.closest(".tabs-bar");
        bar.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === target));
      });
    });
  }

  /* ---------- Page 5: My Bookings & SNS Inbox ---------- */
  function initMyBookingsPage() {
    wireTabs();
    const listWrap = document.getElementById("myBookingsList");
    const notifWrap = document.getElementById("myNotifsList");
    const bCount = document.getElementById("bookingsCount");
    const nCount = document.getElementById("notifsCount");
    let allBookings = [];
    let filterStatus = "all";

    function renderBookings() {
      const items = filterStatus === "all" ? allBookings : allBookings.filter((b) => b.status === filterStatus);
      bCount.textContent = allBookings.length;
      if (!items.length) {
        listWrap.innerHTML = `<div class="empty-state card-glass"><h3>No bookings here yet</h3><p class="muted">Find a movie and lock your favorite seats.</p><a href="/" class="btn btn-primary mt-3">Browse Movies</a></div>`;
        return;
      }
      listWrap.innerHTML = items
        .map(
          (b) => `
          <div class="booking-item">
            <img src="${esc(b.movie_poster)}" alt="${esc(b.movie_title)}" />
            <div>
              <div style="display:flex;align-items:center;gap:0.6rem;flex-wrap:wrap;">
                <h3>${esc(b.movie_title)}</h3>
                <span class="ticket-badge status-${esc(b.status)}">${esc(b.status.toUpperCase())}</span>
              </div>
              <p class="muted small">${esc(b.theatre_name)}, ${esc(b.city)} &bull; ${esc(b.screen_name)} &bull; ${esc(b.format)}</p>
              <p class="mono small mt-2">
                ID: <strong>${esc(b.booking_id)}</strong> &bull;
                ${esc(b.show_date)} ${esc(b.show_time)} &bull;
                Seats: <strong style="color:var(--gold)">${esc((b.seat_codes || []).join(", "))}</strong>
              </p>
            </div>
            <div class="booking-item-actions">
              <strong class="mono" style="color:var(--gold)">${fmtINR(b.total_amount)}</strong>
              <a href="/ticket/${encodeURIComponent(b.booking_id)}" class="btn btn-glass btn-sm">View E-Ticket</a>
              ${
                b.status === "confirmed"
                  ? `<button type="button" class="btn btn-danger-outline btn-sm cancel-item-btn" data-id="${esc(b.booking_id)}">Cancel</button>`
                  : `<button type="button" class="btn btn-ghost btn-sm delete-item-btn" data-id="${esc(b.booking_id)}">Remove</button>`
              }
            </div>
          </div>
        `
        )
        .join("");

      listWrap.querySelectorAll(".cancel-item-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm(`Cancel booking ${btn.dataset.id}?`)) return;
          try {
            await api(`/api/bookings/${encodeURIComponent(btn.dataset.id)}/cancel`, { method: "POST" });
            toast("Booking cancelled & seats released.", "success");
            loadAll();
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });

      listWrap.querySelectorAll(".delete-item-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (!confirm(`Remove cancelled booking ${btn.dataset.id} from history?`)) return;
          try {
            await api(`/api/bookings/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
            toast("Record removed.", "success");
            loadAll();
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    }

    async function loadAll() {
      try {
        const [bRes, nRes] = await Promise.all([api("/api/bookings"), api("/api/notifications")]);
        allBookings = bRes.bookings || [];
        renderBookings();

        const notifs = nRes.notifications || [];
        nCount.textContent = notifs.length;
        if (!notifs.length) {
          notifWrap.innerHTML = `<div class="empty-state card-glass">No SNS notifications yet.</div>`;
        } else {
          notifWrap.innerHTML = notifs
            .map(
              (n) => `
              <div class="notif-card">
                <div class="notif-head">
                  <strong>${esc(n.subject)}</strong>
                  <span class="sns-pill status-${esc(n.status)}">${esc(n.status.toUpperCase())}</span>
                </div>
                <div class="mono small muted">${esc(n.event_type)} &bull; ${esc(n.channel)} &bull; ${esc(n.aws_message_id)} &bull; ${esc(n.created_at)}</div>
                <pre>${esc(n.message)}</pre>
              </div>
            `
            )
            .join("");
        }
      } catch (err) {
        listWrap.innerHTML = `<div class="form-error">${esc(err.message)}</div>`;
      }
    }

    document.querySelectorAll(".chip-filter").forEach((chip) => {
      chip.addEventListener("click", () => {
        filterStatus = chip.dataset.status;
        document.querySelectorAll(".chip-filter").forEach((c) => c.classList.toggle("active", c === chip));
        renderBookings();
      });
    });

    document.getElementById("profileForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/auth/profile", {
          method: "PUT",
          body: JSON.stringify({
            full_name: document.getElementById("profName").value.trim(),
            phone: document.getElementById("profPhone").value.trim(),
            preferred_city: document.getElementById("profCity").value,
          }),
        });
        toast("Profile updated successfully!", "success");
      } catch (err) {
        toast(err.message, "error");
      }
    });

    loadAll();
  }

  /* ---------- Page 6: Auth ---------- */
  function initAuthPage() {
    const params = new URLSearchParams(window.location.search);
    const nextUrl = params.get("next") || "/";
    const initialParam = params.get("tab");

    const switchTab = (tab) => {
      document.querySelectorAll(".auth-tab").forEach((b) => b.classList.toggle("active", b.dataset.authTab === tab));
      document.getElementById("loginForm").classList.toggle("active", tab === "login");
      document.getElementById("registerForm").classList.toggle("active", tab === "register");
    };
    if (initialParam === "register" || initialParam === "login") switchTab(initialParam);

    document.querySelectorAll(".auth-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.authTab));
    });

    document.querySelectorAll(".pw-toggle").forEach((btn) => {
      btn.addEventListener("click", () => {
        const input = document.getElementById(btn.dataset.target);
        if (!input) return;
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        btn.textContent = show ? "Hide" : "Show";
      });
    });

    document.querySelectorAll(".quick-fill").forEach((btn) => {
      btn.addEventListener("click", () => {
        switchTab("login");
        document.getElementById("loginEmail").value = btn.dataset.email;
        document.getElementById("loginPassword").value = btn.dataset.pass;
        toast("Demo credentials filled. Click Sign In!", "info");
      });
    });

    document.getElementById("loginForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = document.getElementById("loginError");
      errBox.hidden = true;
      try {
        const res = await api("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({
            email: document.getElementById("loginEmail").value.trim(),
            password: document.getElementById("loginPassword").value,
          }),
        });
        toast(`Welcome back, ${res.user.full_name}!`, "success");
        window.location.href = res.user.role === "admin" && nextUrl === "/" ? "/admin" : nextUrl;
      } catch (err) {
        errBox.textContent = err.message;
        errBox.hidden = false;
      }
    });

    document.getElementById("registerForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = document.getElementById("registerError");
      errBox.hidden = true;
      try {
        await api("/api/auth/register", {
          method: "POST",
          body: JSON.stringify({
            full_name: document.getElementById("regName").value.trim(),
            email: document.getElementById("regEmail").value.trim(),
            phone: document.getElementById("regPhone").value.trim(),
            preferred_city: document.getElementById("regCity").value,
            password: document.getElementById("regPassword").value,
          }),
        });
        toast("Account created! Welcome to Movie Magic.", "success");
        window.location.href = nextUrl;
      } catch (err) {
        errBox.textContent = err.message;
        errBox.hidden = false;
      }
    });
  }

  /* ---------- Page 7: Admin Console ---------- */
  function initAdminPage() {
    wireTabs();
    let moviesCache = [];
    let theatresCache = [];

    const todayStr = new Date().toISOString().slice(0, 10);
    const sDate = document.getElementById("sDate");
    if (sDate) sDate.value = todayStr;

    async function loadDashboard() {
      try {
        const [stats, movRes, thRes, shRes, bkRes, ntRes] = await Promise.all([
          api("/api/admin/stats"),
          api("/api/movies"),
          api("/api/theatres"),
          api("/api/admin/shows"),
          api("/api/bookings?all=1"),
          api("/api/notifications?all=1"),
        ]);

        // KPIs
        const k = stats.kpis;
        document.getElementById("kpiRevenue").textContent = fmtINR(k.total_revenue);
        document.getElementById("kpiTickets").textContent = k.tickets_sold;
        document.getElementById("kpiBookings").textContent = k.confirmed_bookings;
        document.getElementById("kpiShows").textContent = k.active_shows;
        document.getElementById("kpiMovies").textContent = k.total_movies;
        document.getElementById("kpiNotifs").textContent = k.notifications_sent;

        // Top movies bar chart
        const chart = document.getElementById("topMoviesChart");
        const top = stats.top_movies || [];
        if (!top.length) {
          chart.innerHTML = `<p class="muted">No confirmed bookings revenue yet.</p>`;
        } else {
          const maxRev = Math.max(...top.map((t) => t.revenue), 1);
          chart.innerHTML = top
            .map(
              (m) => `
              <div class="bar-row">
                <span>${esc(m.title)}</span>
                <div class="bar-track"><div class="bar-fill" style="width:${Math.max(6, (m.revenue / maxRev) * 100)}%"></div></div>
                <strong class="mono">${fmtINR(m.revenue)}</strong>
              </div>
            `
            )
            .join("");
        }

        // AWS panel
        const aws = stats.aws_status;
        document.getElementById("adminAwsPanel").innerHTML = `
          <div class="aws-kv"><span>Mode</span><strong class="mono">${esc(aws.mode.toUpperCase())}</strong></div>
          <div class="aws-kv"><span>Engine</span><span>${esc(aws.storage_engine)}</span></div>
          <div class="aws-kv"><span>Region</span><span class="mono">${esc(aws.aws_region)}</span></div>
          <div class="aws-kv"><span>SNS Mode</span><span class="mono">${esc(stats.sns_status.mode.toUpperCase())}</span></div>
          <div class="aws-kv"><span>Topic</span><span class="mono small">${esc(stats.sns_status.topic_arn)}</span></div>
          <div class="aws-kv"><span>Users</span><strong class="mono">${k.total_users}</strong></div>
        `;

        // Movies table
        moviesCache = movRes.movies || [];
        document.getElementById("adminMoviesBody").innerHTML = moviesCache
          .map(
            (m) => `
            <tr>
              <td><strong>${esc(m.title)}</strong></td>
              <td>${esc(m.language)}</td>
              <td>${esc((m.formats || []).join(", "))}</td>
              <td>${m.duration_min}m</td>
              <td>&#9733; ${Number(m.rating).toFixed(1)}</td>
              <td><span class="ticket-badge status-${m.status === "now_showing" ? "confirmed" : "simulated"}">${esc(m.status)}</span></td>
              <td>
                <button type="button" class="btn btn-glass btn-sm edit-movie-btn" data-id="${esc(m.movie_id)}">Edit</button>
                <button type="button" class="btn btn-danger-outline btn-sm del-movie-btn" data-id="${esc(m.movie_id)}">Delete</button>
              </td>
            </tr>
          `
          )
          .join("");

        // Theatres table
        theatresCache = thRes.theatres || [];
        document.getElementById("adminTheatresBody").innerHTML = theatresCache
          .map(
            (t) => `
            <tr>
              <td><strong>${esc(t.name)}</strong></td>
              <td>${esc(t.city)}</td>
              <td>${esc(t.area)}</td>
              <td>${esc((t.screens || []).join(", "))}</td>
              <td>${esc((t.amenities || []).join(", "))}</td>
              <td><button type="button" class="btn btn-danger-outline btn-sm del-theatre-btn" data-id="${esc(t.theatre_id)}">Delete</button></td>
            </tr>
          `
          )
          .join("");

        // Shows table (limit to first 60 for snappy rendering)
        const shows = shRes.shows || [];
        document.getElementById("adminShowsBody").innerHTML = shows
          .slice(0, 60)
          .map(
            (s) => `
            <tr>
              <td class="mono">${esc(s.show_date)} ${esc(s.show_time)}</td>
              <td>${esc(s.movie_title)}</td>
              <td>${esc(s.theatre_name)} (${esc(s.city)})</td>
              <td>${esc(s.screen_name)} &bull; ${esc(s.format)}</td>
              <td class="mono">${s.booked_seats_count}/${s.total_seats}</td>
              <td>
                <a href="/book/${encodeURIComponent(s.show_id)}" class="btn btn-glass btn-sm">Seats</a>
                <button type="button" class="btn btn-danger-outline btn-sm del-show-btn" data-id="${esc(s.show_id)}">Delete</button>
              </td>
            </tr>
          `
          )
          .join("");

        // Bookings table
        document.getElementById("adminBookingsBody").innerHTML = (bkRes.bookings || [])
          .map(
            (b) => `
            <tr>
              <td class="mono"><a href="/ticket/${encodeURIComponent(b.booking_id)}" style="color:var(--gold)">${esc(b.booking_id)}</a></td>
              <td>${esc(b.user_name)}<br/><small class="muted">${esc(b.user_email)}</small></td>
              <td>${esc(b.movie_title)}</td>
              <td class="mono small">${esc(b.show_date)} ${esc(b.show_time)}</td>
              <td class="mono">${esc((b.seat_codes || []).join(", "))}</td>
              <td class="mono">${fmtINR(b.total_amount)}</td>
              <td><span class="ticket-badge status-${esc(b.status)}">${esc(b.status)}</span></td>
              <td><span class="sns-pill status-${esc(b.sns_status || "simulated")}">${esc(b.sns_status || "simulated")}</span></td>
              <td>
                ${
                  b.status === "confirmed"
                    ? `<button type="button" class="btn btn-danger-outline btn-sm admin-cancel-bk" data-id="${esc(b.booking_id)}">Cancel</button>`
                    : `<span class="muted small">—</span>`
                }
              </td>
            </tr>
          `
          )
          .join("");

        // Notifications
        document.getElementById("adminNotifsList").innerHTML = (ntRes.notifications || [])
          .map(
            (n) => `
            <div class="notif-card">
              <div class="notif-head">
                <strong>${esc(n.subject)}</strong>
                <span class="sns-pill status-${esc(n.status)}">${esc(n.status.toUpperCase())}</span>
              </div>
              <div class="mono small muted">To: ${esc(n.recipient_email)} &bull; ${esc(n.event_type)} &bull; ${esc(n.channel)} &bull; ${esc(n.aws_message_id)}</div>
              <pre>${esc(n.message)}</pre>
            </div>
          `
          )
          .join("");

        // Wire row actions
        document.querySelectorAll(".edit-movie-btn").forEach((btn) => {
          btn.addEventListener("click", () => {
            const m = moviesCache.find((x) => x.movie_id === btn.dataset.id);
            if (!m) return;
            document.getElementById("movieModalTitle").textContent = "Edit Movie";
            document.getElementById("mId").value = m.movie_id;
            document.getElementById("mTitle").value = m.title;
            document.getElementById("mTagline").value = m.tagline || "";
            document.getElementById("mSynopsis").value = m.synopsis || "";
            document.getElementById("mLang").value = m.language || "English";
            document.getElementById("mDuration").value = m.duration_min || 130;
            document.getElementById("mCert").value = m.certificate || "UA";
            document.getElementById("mGenres").value = (m.genres || []).join(", ");
            document.getElementById("mFormats").value = (m.formats || []).join(", ");
            document.getElementById("mRating").value = m.rating || 4.5;
            document.getElementById("mDirector").value = m.director || "";
            document.getElementById("mStatus").value = m.status || "now_showing";
            document.getElementById("mCast").value = (m.cast || []).join(", ");
            document.getElementById("mPoster").value = m.poster_url || "/static/images/poster-solaris.svg";
            openModal("movieModal");
          });
        });
        document.querySelectorAll(".del-movie-btn").forEach((btn) => {
          btn.addEventListener("click", async () => {
            if (!confirm("Delete this movie and all of its shows?")) return;
            await api(`/api/admin/movies/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
            toast("Movie deleted.", "success");
            loadDashboard();
          });
        });
        document.querySelectorAll(".del-theatre-btn").forEach((btn) => {
          btn.addEventListener("click", async () => {
            if (!confirm("Delete this theatre and its shows?")) return;
            await api(`/api/admin/theatres/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
            toast("Theatre deleted.", "success");
            loadDashboard();
          });
        });
        document.querySelectorAll(".del-show-btn").forEach((btn) => {
          btn.addEventListener("click", async () => {
            if (!confirm("Remove this showtime?")) return;
            await api(`/api/admin/shows/${encodeURIComponent(btn.dataset.id)}`, { method: "DELETE" });
            toast("Show removed.", "success");
            loadDashboard();
          });
        });
        document.querySelectorAll(".admin-cancel-bk").forEach((btn) => {
          btn.addEventListener("click", async () => {
            if (!confirm(`Cancel booking ${btn.dataset.id} and release seats?`)) return;
            await api(`/api/bookings/${encodeURIComponent(btn.dataset.id)}/cancel`, { method: "POST" });
            toast("Booking cancelled.", "success");
            loadDashboard();
          });
        });
      } catch (err) {
        toast(err.message, "error");
      }
    }

    // Add Movie modal
    document.getElementById("addMovieBtn").addEventListener("click", () => {
      document.getElementById("movieForm").reset();
      document.getElementById("mId").value = "";
      document.getElementById("movieModalTitle").textContent = "Add New Movie";
      openModal("movieModal");
    });

    document.getElementById("movieForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = document.getElementById("mId").value;
      const payload = {
        title: document.getElementById("mTitle").value.trim(),
        tagline: document.getElementById("mTagline").value.trim(),
        synopsis: document.getElementById("mSynopsis").value.trim(),
        language: document.getElementById("mLang").value.trim(),
        duration_min: Number(document.getElementById("mDuration").value),
        certificate: document.getElementById("mCert").value,
        genres: document.getElementById("mGenres").value,
        formats: document.getElementById("mFormats").value,
        rating: Number(document.getElementById("mRating").value),
        director: document.getElementById("mDirector").value.trim(),
        status: document.getElementById("mStatus").value,
        cast: document.getElementById("mCast").value,
        poster_url: document.getElementById("mPoster").value.trim(),
      };
      try {
        if (id) {
          await api(`/api/admin/movies/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(payload) });
          toast("Movie updated!", "success");
        } else {
          await api("/api/admin/movies", { method: "POST", body: JSON.stringify(payload) });
          toast("Movie added to catalog!", "success");
        }
        closeModal("movieModal");
        loadDashboard();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Add Theatre
    document.getElementById("addTheatreBtn").addEventListener("click", () => {
      document.getElementById("theatreForm").reset();
      openModal("theatreModal");
    });
    document.getElementById("theatreForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/admin/theatres", {
          method: "POST",
          body: JSON.stringify({
            name: document.getElementById("tName").value.trim(),
            city: document.getElementById("tCity").value.trim(),
            area: document.getElementById("tArea").value.trim(),
            address: document.getElementById("tAddress").value.trim(),
            screens: document.getElementById("tScreens").value,
            amenities: document.getElementById("tAmenities").value,
          }),
        });
        toast("Theatre added!", "success");
        closeModal("theatreModal");
        loadDashboard();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Schedule Show
    document.getElementById("addShowBtn").addEventListener("click", () => {
      const mSel = document.getElementById("sMovie");
      const tSel = document.getElementById("sTheatre");
      mSel.innerHTML = moviesCache.map((m) => `<option value="${esc(m.movie_id)}">${esc(m.title)}</option>`).join("");
      tSel.innerHTML = theatresCache.map((t) => `<option value="${esc(t.theatre_id)}">${esc(t.name)} (${esc(t.city)})</option>`).join("");
      openModal("showModal");
    });
    document.getElementById("showForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/admin/shows", {
          method: "POST",
          body: JSON.stringify({
            movie_id: document.getElementById("sMovie").value,
            theatre_id: document.getElementById("sTheatre").value,
            show_date: document.getElementById("sDate").value,
            show_time: document.getElementById("sTime").value,
            screen_name: document.getElementById("sScreen").value.trim(),
            format: document.getElementById("sFormat").value,
            price_regular: Number(document.getElementById("sPriceReg").value),
            price_premium: Number(document.getElementById("sPricePrem").value),
            price_recliner: Number(document.getElementById("sPriceRec").value),
          }),
        });
        toast("Showtime scheduled!", "success");
        closeModal("showModal");
        loadDashboard();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Test SNS notification
    document.getElementById("testSnsBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/admin/sns/test", { method: "POST", body: JSON.stringify({}) });
        toast(res.message, "success");
        loadDashboard();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    // Reset Demo Data
    document.getElementById("resetDemoBtn")?.addEventListener("click", async () => {
      if (!confirm("Reset local demo data back to the initial seeded movies, shows, and bookings?")) return;
      try {
        await api("/api/admin/reset-demo", { method: "POST" });
        toast("Demo database restored to defaults.", "success");
        loadDashboard();
      } catch (err) {
        toast(err.message, "error");
      }
    });

    loadDashboard();
  }

  document.addEventListener("DOMContentLoaded", initGlobalChrome);

  window.MovieMagic = {
    initHomePage,
    initMovieDetail,
    initSeatSelection,
    initTicketPage,
    initMyBookingsPage,
    initAuthPage,
    initAdminPage,
  };
})();
