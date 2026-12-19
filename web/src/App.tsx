import { useEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";
import LocalKiro from "./pages/LocalKiro";
import "./styles/base.css";
import "./styles/density.css";

type Theme = "light" | "dark";

function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() =>
    document.documentElement.dataset.theme === "dark" ? "dark" : "light",
  );
  const toggle = () => {
    const next: Theme = theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem("unpack-theme", next);
    } catch {
      /* private mode */
    }
    setTheme(next);
  };
  return [theme, toggle];
}

export function Mark({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 26 26" aria-hidden="true">
      <rect x="1" y="1" width="16" height="16" rx="4" fill="var(--agent)" />
      <rect x="9" y="9" width="16" height="16" rx="4" fill="var(--human)" fillOpacity="0.92" />
    </svg>
  );
}

export default function App() {
  const [theme, toggle] = useTheme();

  useEffect(() => {
    document.body.dataset.ready = "true";
  }, []);

  return (
    <>
      <header className="nav">
        <div className="wrap nav-in">
          <a className="brand" href="#/">
            <Mark />
            Unpack
          </a>
          <nav className="nav-links" aria-label="Main">
            <a href="#/" aria-current="page">
              Sessions &amp; Insights
            </a>
          </nav>
          <div className="nav-end">
            <button
              type="button"
              className="btn icon-btn"
              onClick={toggle}
              aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
            >
              {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
            </button>
          </div>
        </div>
      </header>
      <LocalKiro />
    </>
  );
}
