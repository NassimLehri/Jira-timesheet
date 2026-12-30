  const personFilter = document.getElementById('person-filter');
  const weekFilter = document.getElementById('week-filter');
  const filterSummary = document.getElementById('filter-summary');
  const sections = Array.from(document.querySelectorAll('.week'));
  const groups = sections.flatMap(section => Array.from(section.querySelectorAll('.person-group')));
  const personName = group => group.querySelector('.person-name').textContent.trim();
  const people = Array.from(new Set(groups.map(personName)))
    .sort((left, right) => left.localeCompare(right, 'fr'));

  people.forEach(person => {
    const option = document.createElement('option');
    option.value = person;
    option.textContent = person;
    personFilter.appendChild(option);
  });

  sections.forEach((section, index) => {
    const option = document.createElement('option');
    option.value = String(index);
    option.textContent = section.querySelector('h2').textContent.trim();
    weekFilter.appendChild(option);
  });

  function applyFilters() {
    const selectedPerson = personFilter.value;
    const selectedWeek = weekFilter.value;
    let visibleRows = 0;

    sections.forEach((section, index) => {
      const weekMatches = selectedWeek === '' || selectedWeek === String(index);
      let sectionRows = 0;
      section.querySelectorAll('.person-group').forEach(group => {
        const visible = weekMatches && (selectedPerson === '' || personName(group) === selectedPerson);
        group.hidden = !visible;
        if (visible) {
          sectionRows += group.querySelectorAll('tbody tr').length;
        }
      });
      visibleRows += sectionRows;
      section.hidden = !weekMatches || (selectedPerson !== '' && sectionRows === 0);
    });

    filterSummary.textContent = visibleRows === 0
      ? 'Aucune ligne ne correspond à ces filtres.'
      : `${visibleRows} ligne(s) visible(s)` + (selectedPerson ? ` pour ${selectedPerson}.` : '.');
  }

  let printState = null;
  window.addEventListener('beforeprint', () => {
    if (printState) return;
    printState = groups.map(group => group.open);
    groups.forEach(group => { group.open = true; });
  });
  window.addEventListener('afterprint', () => {
    if (!printState) return;
    groups.forEach((group, index) => { group.open = printState[index]; });
    printState = null;
  });

  personFilter.addEventListener('change', applyFilters);
  weekFilter.addEventListener('change', applyFilters);
  document.getElementById('filter-reset').addEventListener('click', () => {
    personFilter.value = '';
    weekFilter.value = '';
    applyFilters();
  });
  applyFilters();
