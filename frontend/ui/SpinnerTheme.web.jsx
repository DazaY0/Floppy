import React, { useEffect, useRef, useState } from 'react';
import { Spinner as SharedSpinner } from './Spinner';
import { resolveColor, rootStyle } from './rootStyle.web';

// Translate the existing document theme into the concrete native color contract.
export function Spinner({ size = 16, tone = 'accent' }) {
  const readColor = () => {
    if (tone === 'white') return '#fff';
    const fallback = tone === 'muted' ? '#adb5bd' : '#6366f1';
    const value = rootStyle().getPropertyValue(tone === 'muted' ? '--color-text-muted' : '--color-indigo-500').trim();
    return resolveColor(value, fallback);
  };
  const [color, setColor] = useState(readColor);
  const prevTone = useRef(tone);
  useEffect(() => {
    const update = () => setColor(readColor());
    if (prevTone.current !== tone) {
      prevTone.current = tone;
      update();
    }
    const observer = new MutationObserver(update);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'style'] });
    const scheme = window.matchMedia('(prefers-color-scheme: dark)');
    scheme.addEventListener('change', update);
    return () => { observer.disconnect(); scheme.removeEventListener('change', update); };
  }, [tone]);
  return <SharedSpinner size={size} color={color} />;
}
