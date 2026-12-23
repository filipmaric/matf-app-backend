/* Copyright (c) 2026 Filip Marić. See LICENCE. */

document.querySelectorAll('.sortable-course-table').forEach((table) => {
    const tbody = table.querySelector('tbody');
    const buttons = [...table.querySelectorAll('.sortable-column')];
    const sortState = new Map();

    function sortRows(button) {
        const key = button.dataset.sortKey;
        const type = button.dataset.sortType || 'text';
        const direction = sortState.get(key) === 'ascending' ? 'descending' : 'ascending';
        sortState.clear();
        sortState.set(key, direction);

        const columnIndex = [...button.closest('tr').children].indexOf(button.closest('th'));
        const rows = [...tbody.querySelectorAll('tr')];
        rows.sort((left, right) => {
            const leftValue = left.children[columnIndex]?.textContent.trim() || '';
            const rightValue = right.children[columnIndex]?.textContent.trim() || '';
            let comparison;
            if (type === 'number') {
                comparison = Number(leftValue) - Number(rightValue);
            } else {
                comparison = leftValue.localeCompare(rightValue, 'sr', { sensitivity: 'base' });
            }
            return direction === 'ascending' ? comparison : -comparison;
        });
        rows.forEach((row) => tbody.appendChild(row));

        buttons.forEach((candidate) => {
            candidate.closest('th').setAttribute(
                'aria-sort', candidate === button ? direction : 'none',
            );
        });
    }

    buttons.forEach((button) => {
        button.closest('th').setAttribute('aria-sort', 'none');
        button.addEventListener('click', () => sortRows(button));
    });
});
