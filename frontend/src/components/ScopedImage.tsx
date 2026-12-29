import { useEffect, useRef, useState, type CSSProperties } from 'react'

/**
 * Renders an image fetched with workspace/branch headers as an object URL,
 * revoking the blob URL on unmount or key change.
 */
export function ScopedImage({
  cacheKey,
  load,
  alt,
  className,
  style,
}: {
  cacheKey: string
  load: () => Promise<string>
  alt: string
  className?: string
  style?: CSSProperties
}) {
  const [loaded, setLoaded] = useState<{ key: string; url: string | null }>({
    key: cacheKey,
    url: null,
  })
  const loadRef = useRef(load)
  useEffect(() => {
    loadRef.current = load
  }, [load])

  useEffect(() => {
    let active = true
    let created: string | null = null
    void loadRef
      .current()
      .then((nextUrl) => {
        if (!active) {
          if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(nextUrl)
          return
        }
        created = nextUrl
        setLoaded({ key: cacheKey, url: nextUrl })
      })
      .catch((err: unknown) => {
        if (active) {
          console.warn('Could not load scoped image.', err)
          setLoaded({ key: cacheKey, url: null })
        }
      })
    return () => {
      active = false
      if (created && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(created)
    }
  }, [cacheKey])

  const url = loaded.key === cacheKey ? loaded.url : null
  if (!url) return null
  return <img src={url} alt={alt} className={className} style={style} decoding="async" />
}
