import sys
from urllib.parse import urlparse, unquote

from database import get_database_url, initialize_database


def main():
    try:
        database_url = get_database_url().strip()
        parsed = urlparse(database_url)

        if parsed.scheme not in ("postgres", "postgresql"):
            print("[DATABASE ADMIN] URL PostgreSQL inválida.")
            return 1

        database_name = unquote(parsed.path.lstrip("/"))

        if not database_name or not parsed.hostname:
            print("[DATABASE ADMIN] Não foi possível identificar a base de dados.")
            return 1

        print("\n=== Inicialização administrativa da base de dados ===")
        print(f"Servidor: {parsed.hostname}")
        print(f"Base de dados: {database_name}")
        print("\nEsta operação pode criar ou alterar estruturas normais,")
        print("criar o workspace padrão, quando aplicável.")
        print("Não executa as migrações multi-organização 001, 002, 003 ou 004.")
        print("\nNenhuma operação foi ainda executada.")

        expected_confirmation = f"INICIALIZAR {database_name}"
        print("\nPara confirmar, escreva exactamente:")
        print(expected_confirmation)

        confirmation = input("> ").strip()

        if confirmation != expected_confirmation:
            print("[DATABASE ADMIN] Operação cancelada.")
            return 0

        print("[DATABASE ADMIN] A executar inicialização...")
        success = initialize_database()

        if success:
            print("[DATABASE ADMIN] Inicialização concluída.")
            return 0

        print("[DATABASE ADMIN] Inicialização falhou. Consulte os registos.")
        return 1

    except Exception as error:
        print(
            "[DATABASE ADMIN] Erro: "
            f"{type(error).__name__}."
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
