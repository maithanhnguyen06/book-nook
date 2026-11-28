async function loadBooks(apiUrl, containerId) {
    const bookContainer = document.querySelector(`#${containerId}`);

    if (!bookContainer) {
        console.error(`Fant ikke elementet med id="${containerId}"`)
        return;
    }

    try {
        const response = await fetch(apiUrl);
        const books = await response.json();

        if (!response.ok || !Array.isArray(books)) {
            throw new Error(books.error || "Kunne ikke hente bøkene"
            );
        }

        bookContainer.replaceChildren();

        if (books.length === 0) {
            bookContainer.textContent = "Ingen bøker å vise";
            return;
        }

        books.forEach((book) => {
            const card = document.createElement("article");
            card.className = "book-card";

            const link = document.createElement("a");
            link.href = `/books/${encodeURIComponent(book.id)}`
            link.className = "book-details-link";

            if (book.cover_url) {
                const cover = document.createElement("img");
                cover.src = book.cover_url;
                cover.alt = `Omslaget til ${book.title}`;
                link.append(cover);
            }

            const title = document.createElement("h3");
            title.textContent = book.title || "Ukjent tittel";
            link.append(title)

            const author = document.createElement("p");
            author.textContent = book.author || "Ukjent forfatter";

            card.append(link, author);

            if (book.publication_year) {
                const year = document.createElement("p");
                year.textContent = `Publisert: ${book.publication_year}`;
                card.append(year);
            }

            bookContainer.append(card);
        });
    } catch(error) {
            bookContainer.textContent = "Bøkene kunne ikke lastes inn";
            console.error(error);
    }
}

loadBooks("/api/popular-books", "popular-books");
loadBooks("/api/new-books", "new-books");
loadBooks("/api/discover-books", "discover-books");