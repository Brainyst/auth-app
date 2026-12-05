
import { useNavigate } from "react-router-dom";
import { useAuth } from "../AuthContext";
import "../App.css";

function Dashboard() {
  const { user, setUser } = useAuth();
  const navigate = useNavigate();

  async function handleLogout() {
    try {
      const response = await fetch(
        "http://localhost:5000/api/auth/logout",
        {
          method: "POST",
          credentials: "include",
        }
      );

      if (!response.ok) {
        throw new Error("Logout failed. Please try again.");
      }

      setUser(null);
      navigate("/login", { replace: true });
    } catch (error) {
      alert(error.message);
    }
  }

  return (
    <main className="page-container">
      <section className="auth-card">
        <h1>Welcome, {user.name}!</h1>

        <p className="subtitle">
          You have successfully logged in.
        </p>

        <div className="user-details">
          <p>
            <strong>Name:</strong> {user.name}
          </p>

          <p>
            <strong>Email:</strong> {user.email}
          </p>

          <p>
            <strong>User ID:</strong> {user.id}
          </p>
        </div>

        <button
          type="button"
          onClick={handleLogout}
          className="auth-button"
        >
          Logout
        </button>
      </section>
    </main>
  );
}

export default Dashboard;
