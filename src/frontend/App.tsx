import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import {
    listItemsApiItemsGet,
    searchItemsApiSearchGet
    } from './openapi/sdk.gen';
import type { DocumentOut, DocumentSearchHit } from "./openapi/types.gen"
import { useDebouncedValue } from './useDebouncedValue';

const PAGE_SIZE = 25;

type CatalogItem = DocumentOut & Partial<Pick<DocumentSearchHit, 'search_score'>>;

function safeHttpUrl(raw: string): string | null {
    try {
        const url = new URL(raw);
        return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : null;
        } catch {
            return null;
            }
    }

export function App() {
    const [query, setQuery] = useState('');
    const [page, setPage] = useState(0);

    const debouncedQuery = useDebouncedValue(query, 250);
    const normalizedTerms = debouncedQuery
        .split(',')
        .map((part) => part.trim())
        .filter(Boolean)
        .join(', ');
    const isSearching = normalizedTerms.length > 0;

    const browseQuery = useQuery({
        queryKey: ['documents', 'browse', page],
        queryFn: async () => {
            const { data, error } = await listItemsApiItemsGet({
                query: { limit: PAGE_SIZE, skip: page * PAGE_SIZE },
            });
            if (error) throw error;
            return data ?? [];
        },
        enabled: !isSearching,
        placeholderData: keepPreviousData,
    });

    const searchQuery = useQuery({
        queryKey: ['documents', 'search', normalizedTerms],
        queryFn: async () => {
            const { data, error } = await searchItemsApiSearchGet({
                query: { q: normalizedTerms, limit: 50 },
            });
            if (error) throw error;
            return data ?? [];
            },
        enabled: isSearching,
        placeholderData: keepPreviousData,
    });

    const active = isSearching ? searchQuery : browseQuery;
    const items: CatalogItem[] = active.data ?? [];

    return (
         <main style={{ maxWidth: 880, margin: '2rem auto', padding: '0 1rem', fontFamily: 'system-ui, sans-serif' }}>
      <h1>NIST Publications</h1>

      <div style={{ display: 'flex', gap: '0.5rem', marginBottom: '1rem' }}>
        <input
          type="search"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setPage(0);
          }}
          placeholder="Search doc key, title, abstract, author (comma-separated)…"
          aria-label="Search publications"
          style={{ flex: 1, padding: '0.6rem 0.75rem', fontSize: '1rem' }}
        />
        {query && (
          <button
            type="button"
            onClick={() => {
              setQuery('');
              setPage(0);
            }}
          >
            Clear
          </button>
        )}
      </div>

      <p style={{ color: '#555', fontSize: '0.9rem', minHeight: '1.4em' }}>
        {active.isFetching
          ? 'Loading…'
          : isSearching
            ? `${items.length} match${items.length === 1 ? '' : 'es'} for "${normalizedTerms}"`
            : `Page ${page + 1} · showing ${items.length} newest`}
      </p>

      {active.isError && (
        <p role="alert" style={{ color: '#b00020' }}>
          Failed to load publications.
        </p>
      )}

      {!active.isLoading && !active.isError && items.length === 0 && (
        <p>No matching documents.</p>
      )}

      <ul style={{ listStyle: 'none', padding: 0, display: 'grid', gap: '1rem' }}>
        {items.map((doc) => {
          const nistUrl = safeHttpUrl(doc.nist_page_url);
          const pdfUrl = safeHttpUrl(doc.pdf_download_link);
          const published = new Date(doc.publication_date).toLocaleDateString(undefined, {
            year: 'numeric',
            month: 'short',
            day: 'numeric',
          });

          return (
            <li
              key={doc.id}
              style={{ border: '1px solid #ddd', borderRadius: 8, padding: '1rem' }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', gap: '1rem', fontSize: '0.85rem', color: '#555' }}>
                <strong>{doc.doc_key}</strong>
                <span>
                  {published}
                  {typeof doc.search_score === 'number' ? ` · score ${doc.search_score}` : ''}
                </span>
              </div>

              <h2 style={{ fontSize: '1.1rem', margin: '0.35rem 0' }}>{doc.title}</h2>

              {doc.authors.length > 0 && (
                <p style={{ margin: '0 0 0.5rem', fontSize: '0.9rem', color: '#444' }}>
                  {doc.authors.join(', ')}
                </p>
              )}

              <p style={{ margin: '0 0 0.75rem', lineHeight: 1.45 }}>{doc.abstract}</p>

              <div style={{ display: 'flex', gap: '1rem', fontSize: '0.9rem' }}>
                {nistUrl && (
                  <a href={nistUrl} target="_blank" rel="noreferrer">
                    NIST page
                  </a>
                )}
                {pdfUrl && (
                  <a href={pdfUrl} target="_blank" rel="noreferrer">
                    PDF
                  </a>
                )}
              </div>
            </li>
          );
        })}
      </ul>

      {!isSearching && (
        <nav aria-label="Pagination" style={{ display: 'flex', gap: '0.75rem', marginTop: '1.5rem' }}>
          <button
            type="button"
            disabled={page === 0}
            onClick={() => setPage((p) => Math.max(0, p - 1))}
          >
            Previous
          </button>
          <button
            type="button"
            disabled={items.length < PAGE_SIZE || active.isFetching}
            onClick={() => setPage((p) => p + 1)}
          >
            Next
          </button>
        </nav>
      )}
    </main>
  )
}