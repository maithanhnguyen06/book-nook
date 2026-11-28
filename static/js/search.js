const searchInput = document.querySelector("#book-search");
const resultsList = document.querySelector("#search-results")

let debounceTimer;

function hideResults() {
    resultsList.replaceChildren();
    resultsList.hidden = true;
    searchInput.setAttribute("aria-expanded", "false")
}

function showMessage(message) {
    const item = document.createElement("li");
    item.textContent = message;
    item.className = "search-message";

    resultsList.replaceChildren(item);
    resultsList.hidden = false;
    searchInput.setAttribute("aria-expanded", "true");
}

async function searchBooks(query) {
    try {
        const params = new URLSearchParams({ q: query});
        const response = await fetch(`/api/search?${params}`);

        if (!response.ok) {
            throw new Error("Søket kunne ikke gjennomføres")
        }

        const books = await response.json();
        resultsList.replaceChildren();

        if (books.length === 0) {
            showMessage("Fant ingen bøker");
            return;
        }

        books.forEach((book) => {
            const item = document.createElement("li");
            item.setAttribute("role", "option");

            const link = document.createElement("a");
            link.href = `/books/${encodeURIComponent(book.id)}`;
            link.className = "search-result-link";

            if (book.cover_url) {
                const cover = document.createElement("img");
                cover.src = book.cover_url;
                cover.alt = "";
                cover.className = "search-result-cover";
                link.append(cover);
            }

            const text = document.createElement("span");

            const title = document.createElement("strong");
            title.textContent = book.title || "Ukjent tittel";

            const author = document.createElement("span");
            author.textContent = book.author || "Ukjent forfatter";

            text.append(title, author);
            link.append(text);
            item.append(link);
            resultsList.append(item);
        });

        resultsList.hidden = false;
        searchInput.setAttribute("aria-expanded", "true");
    } catch (error) {
        showMessage("Kunne ikke hente fra søkeforslag");
        console.error(error);
    }
}

searchInput.addEventListener("input", () => {
    clearTimeout(debounceTimer);

    const query = searchInput.value.trim();

    if (query.length < 2) {
        hideResults();
        return;
    }

    debounceTimer = setTimeout(() => {
        searchBooks(query);
    }, 300)
});

document.addEventListener("click", (event) => {
    if (!event.target.closest(".search-wrapper")) {
        hideResults();
    }
});

searchInput.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        hideResults();
    }
});