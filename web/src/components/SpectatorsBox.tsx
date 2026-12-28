import { useId } from "react";
import type { SpectatorSummary } from "../types";
import { useGameMenuPopover } from "../hooks/useGameMenuPopover";
import { ProfileIcon } from "./ProfileIcon";
import "../spectators-box.css";

function SpectatorEyeIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path
        fillRule="evenodd"
        d="M12 4.75C6.5 4.75 2.2 8.2 0.8 11.55C0.65 11.84 0.65 12.16 0.8 12.45C2.2 15.8 6.5 19.25 12 19.25C17.5 19.25 21.8 15.8 23.2 12.45C23.35 12.16 23.35 11.84 23.2 11.55C21.8 8.2 17.5 4.75 12 4.75ZM12 6.8A5.2 5.2 0 1 0 12 17.2A5.2 5.2 0 1 0 12 6.8ZM11.65 8.82A3.2 3.2 0 1 1 8.82 11.65A2 2 0 0 0 11.65 8.82Z"
      />
    </svg>
  );
}

export function SpectatorsBox({
  spectators,
}: {
  spectators?: SpectatorSummary;
}) {
  const users = spectators?.users ?? [];
  const guestCount = spectators?.guestCount ?? 0;
  const total = users.length + guestCount;
  if (total === 0) return null;
  return (
    <SpectatorsPopover users={users} guestCount={guestCount} total={total} />
  );
}

function SpectatorsPopover({
  users,
  guestCount,
  total,
}: {
  users: NonNullable<SpectatorSummary["users"]>;
  guestCount: number;
  total: number;
}) {
  const { menu, panel, close, open } = useGameMenuPopover();
  const id = useId();

  const accessibleLabel =
    total === 1 ? "1 spectator watching" : `${total} spectators watching`;

  return (
    <details className="game-menu spectator-menu" ref={menu}>
      <summary
        role="button"
        aria-label={accessibleLabel}
        title={accessibleLabel}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={`${id}-panel`}
      >
        <SpectatorEyeIcon />
        <span className="spectator-label spectator-count">{total}</span>
      </summary>
      <div
        className="game-menu-panel spectator-menu-panel"
        ref={panel}
        id={`${id}-panel`}
        role="dialog"
        aria-hidden={!open}
        aria-labelledby={`${id}-title`}
      >
        <div className="game-menu-heading">
          <h2 id={`${id}-title`} className="spectator-menu-title">
            <SpectatorEyeIcon />
            <span>Watching ({total})</span>
          </h2>
          <button
            type="button"
            className="game-menu-close"
            aria-label="Close spectators list"
            onClick={() => close(true)}
          >
            <svg
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.7"
              strokeLinecap="round"
              aria-hidden="true"
            >
              <path d="m6 6 12 12M6 18 18 6" />
            </svg>
          </button>
        </div>
        <ul className="spectator-list">
          {users.map((spec, index) => (
            <li key={`${spec.name}-${index}`} className="spectator-row">
              <span className="spectator-icon">
                <ProfileIcon name={spec.icon} />
              </span>
              <span className="spectator-name">{spec.name}</span>
              {spec.you && <span className="spectator-you">you</span>}
            </li>
          ))}
          {guestCount > 0 && (
            <li className="spectator-row spectator-row-guest">
              <span className="spectator-icon">
                <ProfileIcon name="user" />
              </span>
              <span className="spectator-name">
                {guestCount === 1 ? "1 guest" : `${guestCount} guests`}
              </span>
            </li>
          )}
        </ul>
      </div>
    </details>
  );
}
