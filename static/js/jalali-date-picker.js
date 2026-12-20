(() => {
  const dayLength = 86_400_000;
  const calendarFormatter = new Intl.DateTimeFormat("en-u-ca-persian-nu-latn", {
    calendar: "persian",
    day: "numeric",
    month: "numeric",
    year: "numeric",
    timeZone: "UTC",
  });
  const monthFormatter = new Intl.DateTimeFormat("fa-IR-u-ca-persian", {
    calendar: "persian",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  const weekdayFormatter = new Intl.DateTimeFormat("fa-IR", {
    weekday: "short",
    timeZone: "UTC",
  });
  const faDigits = new Intl.NumberFormat("fa-IR", { useGrouping: false });

  function partsAt(timestamp) {
    return Object.fromEntries(
      calendarFormatter.formatToParts(new Date(timestamp))
        .filter((part) => part.type !== "literal")
        .map((part) => [part.type, Number(part.value)]),
    );
  }

  function parseJalali(value) {
    const normalized = value
      .replace(/[۰-۹]/g, (digit) => String("۰۱۲۳۴۵۶۷۸۹".indexOf(digit)))
      .replace(/[٠-٩]/g, (digit) => String("٠١٢٣٤٥٦٧٨٩".indexOf(digit)))
      .trim();
    const match = normalized.match(/^(\d{4})\/(\d{1,2})\/(\d{1,2})$/);
    if (!match) return null;
    return { year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) };
  }

  function monthDates(year, month) {
    const dates = [];
    const start = Date.UTC(year + 620, 0, 1);
    const end = Date.UTC(year + 623, 0, 1);
    for (let timestamp = start; timestamp < end; timestamp += dayLength) {
      const parts = partsAt(timestamp);
      if (parts.year === year && parts.month === month) {
        dates.push({ timestamp, day: parts.day });
      }
    }
    return dates;
  }

  function makeButton(label, className) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = label;
    return button;
  }

  document.querySelectorAll("[data-jalali-date-picker]").forEach((picker) => {
    const input = picker.querySelector("input");
    const trigger = picker.querySelector(".jalali-date-trigger");
    const calendar = picker.querySelector(".jalali-calendar");
    const heading = picker.querySelector("[data-calendar-heading]");
    const weekdays = picker.querySelector(".jalali-calendar-weekdays");
    const days = picker.querySelector(".jalali-calendar-days");
    const previous = picker.querySelector("[data-calendar-previous]");
    const next = picker.querySelector("[data-calendar-next]");
    const clear = picker.querySelector("[data-calendar-clear]");
    let visibleMonth = null;

    if (!input || !trigger || !calendar || typeof Intl.DateTimeFormat.prototype.formatToParts !== "function") {
      return;
    }

    function showCalendar() {
      const initial = parseJalali(input.value) || partsAt(Date.now());
      visibleMonth = { year: initial.year, month: initial.month };
      calendar.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      renderCalendar();
      const selected = days.querySelector('[aria-current="date"]');
      (selected || days.querySelector("button"))?.focus();
    }

    function closeCalendar(restoreFocus = false) {
      calendar.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
      if (restoreFocus) input.focus();
    }

    function renderCalendar() {
      const dates = monthDates(visibleMonth.year, visibleMonth.month);
      if (!dates.length) return;

      heading.textContent = monthFormatter.format(new Date(dates[0].timestamp));
      weekdays.replaceChildren();
      for (let index = 0; index < 7; index += 1) {
        const timestamp = Date.UTC(2026, 2, 21 + index);
        const weekday = document.createElement("span");
        weekday.textContent = weekdayFormatter.format(new Date(timestamp));
        weekdays.append(weekday);
      }

      days.replaceChildren();
      const firstDayOffset = (new Date(dates[0].timestamp).getUTCDay() + 1) % 7;
      for (let index = 0; index < firstDayOffset; index += 1) {
        const blank = document.createElement("span");
        blank.className = "jalali-calendar-empty";
        blank.setAttribute("aria-hidden", "true");
        days.append(blank);
      }

      const selected = parseJalali(input.value);
      dates.forEach(({ timestamp, day }) => {
        const button = makeButton(faDigits.format(day), "jalali-calendar-day");
        const current = partsAt(timestamp);
        const isSelected = selected
          && selected.year === current.year
          && selected.month === current.month
          && selected.day === current.day;
        button.setAttribute("aria-label", `${faDigits.format(current.year)}/${faDigits.format(current.month).padStart(2, "۰")}/${faDigits.format(day).padStart(2, "۰")}`);
        button.setAttribute("tabindex", isSelected ? "0" : "-1");
        if (isSelected) button.setAttribute("aria-current", "date");
        button.addEventListener("click", () => {
          const monthText = String(current.month).padStart(2, "0");
          const dayText = String(day).padStart(2, "0");
          input.value = `${current.year}/${monthText}/${dayText}`.replace(/\d/g, (digit) => faDigits.format(Number(digit)));
          input.dispatchEvent(new Event("input", { bubbles: true }));
          input.dispatchEvent(new Event("change", { bubbles: true }));
          closeCalendar(true);
        });
        button.addEventListener("keydown", (event) => {
          const buttons = [...days.querySelectorAll("button")];
          const currentIndex = buttons.indexOf(button);
          const moves = { ArrowLeft: 1, ArrowRight: -1, ArrowUp: -7, ArrowDown: 7 };
          if (event.key in moves) {
            event.preventDefault();
            const target = buttons[currentIndex + moves[event.key]];
            if (target) target.focus();
          }
        });
        days.append(button);
      });
    }

    trigger.addEventListener("click", () => {
      document.querySelectorAll("[data-jalali-date-picker] .jalali-calendar:not([hidden])")
        .forEach((openCalendar) => {
          openCalendar.hidden = true;
          openCalendar.closest("[data-jalali-date-picker]")
            ?.querySelector(".jalali-date-trigger")?.setAttribute("aria-expanded", "false");
        });
      showCalendar();
    });

    previous.addEventListener("click", () => {
      visibleMonth.month -= 1;
      if (visibleMonth.month < 1) {
        visibleMonth.month = 12;
        visibleMonth.year -= 1;
      }
      renderCalendar();
      days.querySelector("button")?.focus();
    });

    next.addEventListener("click", () => {
      visibleMonth.month += 1;
      if (visibleMonth.month > 12) {
        visibleMonth.month = 1;
        visibleMonth.year += 1;
      }
      renderCalendar();
      days.querySelector("button")?.focus();
    });

    clear.addEventListener("click", () => {
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      closeCalendar(true);
    });

    input.addEventListener("input", () => {
      if (!calendar.hidden) renderCalendar();
    });

    document.addEventListener("pointerdown", (event) => {
      if (!picker.contains(event.target) && !calendar.hidden) closeCalendar();
    });

    picker.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !calendar.hidden) {
        event.preventDefault();
        closeCalendar(true);
      }
    });
  });
})();
