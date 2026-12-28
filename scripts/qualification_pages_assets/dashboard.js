"use strict";
// Only controls presentation; all records are already present in the HTML.
const filters = document.getElementById("filters");
const search = document.getElementById("search");
const status = document.getElementById("status");
const difficulty = document.getElementById("difficulty");
const summary = document.getElementById("filter-summary");
const noResults = document.getElementById("no-results");
const rows = Array.from(document.querySelectorAll("[data-role-row]"));
const headings = Array.from(document.querySelectorAll("thead [data-difficulty]"));
function applyFilters() {
  const query = search.value.trim().toLowerCase();
  let visibleRows = 0;
  let matchingCells = 0;
  for (const heading of headings) {
    heading.hidden = difficulty.value !== "all" && heading.dataset.difficulty !== difficulty.value;
  }
  for (const row of rows) {
    let matched = false;
    for (const cell of row.querySelectorAll("[data-cell]")) {
      const visibleDifficulty = difficulty.value === "all" || cell.dataset.difficulty === difficulty.value;
      cell.hidden = !visibleDifficulty;
      const cellMatch = visibleDifficulty &&
        (status.value === "all" || (status.value === "gap" && cell.dataset.open === "true") ||
          (status.value === "unqualified" && cell.dataset.status === "gap") ||
          cell.dataset.status === status.value) &&
        (query === "" || cell.dataset.search.includes(query));
      cell.classList.toggle("muted-cell", !cellMatch && visibleDifficulty);
      if (cellMatch) {
        matched = true;
        matchingCells += 1;
      }
    }
    row.hidden = !matched;
    if (matched) visibleRows += 1;
  }
  noResults.hidden = visibleRows !== 0;
  summary.textContent = "Showing " + visibleRows + " specialities, " + matchingCells + " matching cells.";
}
if (filters && search && status && difficulty && summary && noResults) {
  filters.hidden = false;
  search.addEventListener("input", applyFilters);
  status.addEventListener("change", applyFilters);
  difficulty.addEventListener("change", applyFilters);
  document.getElementById("reset").addEventListener("click", () => {
    search.value = "";
    status.value = "all";
    difficulty.value = "all";
    applyFilters();
    search.focus();
  });
  applyFilters();
}
