import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { useAuth } from "../context/AuthContext";

const links = [
  { to: "/", label: "Dashboard", icon: "📊" },
  { to: "/jobs", label: "Jobs", icon: "💼" },
  { to: "/applications", label: "Applications", icon: "📋" },
  { to: "/questions", label: "Questions", icon: "❓" },
  { to: "/agent", label: "Agent", icon: "🤖" },
  { to: "/profile", label: "Profile", icon: "👤" },
];

export default function Layout() {
  const { user, logout } = useAuth();
  const navigate = useNavigate();

  function handleLogout() {
    logout();
    navigate("/login");
  }

  return (
    <div className="flex h-screen">
      {/* Sidebar */}
      <aside className="w-64 bg-sidebar text-white flex flex-col flex-shrink-0">
        <div className="p-6 border-b border-white/10">
          <h1 className="text-xl font-bold tracking-tight">Job Agent</h1>
          {user && (
            <p className="text-sm text-gray-400 mt-1 truncate">{user.name}</p>
          )}
        </div>

        <nav className="flex-1 py-4">
          {links.map((l) => (
            <NavLink
              key={l.to}
              to={l.to}
              end={l.to === "/"}
              className={({ isActive }) =>
                `flex items-center gap-3 px-6 py-3 text-sm transition-colors ${
                  isActive
                    ? "bg-accent/20 text-white border-r-2 border-accent"
                    : "text-gray-400 hover:text-white hover:bg-white/5"
                }`
              }
            >
              <span>{l.icon}</span>
              {l.label}
            </NavLink>
          ))}
        </nav>

        <div className="p-4 border-t border-white/10 space-y-3">
          {user && (
            <div className="text-xs text-gray-500 space-y-0.5">
              <p className="truncate">{user.location}</p>
              {user.job_titles.length > 0 && (
                <p className="truncate">{user.job_titles.join(", ")}</p>
              )}
            </div>
          )}
          <button
            onClick={handleLogout}
            className="w-full text-left text-xs text-gray-500 hover:text-red-400 transition-colors py-1"
          >
            Sign out
          </button>
        </div>
      </aside>

      {/* Main content */}
      <main className="flex-1 overflow-y-auto">
        <div className="max-w-6xl mx-auto p-8">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
