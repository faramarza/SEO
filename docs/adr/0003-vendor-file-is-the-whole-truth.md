# 0003 A vendor stock file is the whole truth for that vendor
Status: accepted (Dec 21 2026, after order 2000010390)
Context: three unchecked stock rules (discontinued kept on sale, items missing from a file untouched, placeholder qty 2000)
sold a discontinued rug to a school.
Decision: every store product of that vendor not in the file goes out of stock; DISC means out of stock; placeholders are
never stock. Preview lists every change first and warns when more than half the vendor's products are missing.
Consequences: any new vendor rule is checked against real files and against how the store displays it, and flagged to Frank, never invented.
