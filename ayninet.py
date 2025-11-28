from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, validator
import mysql.connector
from mysql.connector import Error
from datetime import datetime
from fastapi.middleware.cors import CORSMiddleware
from typing import Optional

app = FastAPI(title="Sistema de Cobros Mejorado")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DB_CONFIG = {
    'host': 'localhost',
    'user': 'root',
    'password': 'doremifasollasiDo123.',
    'database': 'sistema_cobros_simple'
}

class TransaccionRequest(BaseModel):
    id_tarjetero: int
    uid_tarjeta: str
    pin: str
    monto: float

    @validator('pin')
    def pin_valido(cls, v):
        if not (v.isdigit() and len(v) == 4):
            raise ValueError('PIN debe tener 4 digitos numericos')
        return v

    @validator('monto')
    def monto_positivo(cls, v):
        if v <= 0:
            raise ValueError('Monto debe ser mayor que 0')
        return v

class RegistroTarjetaRequest(BaseModel):
    uid: str
    pin: str
    id_usuario: Optional[int] = None
    ci: Optional[str] = None

    @validator('pin')
    def pin_valido(cls, v):
        if not (v.isdigit() and len(v) == 4):
            raise ValueError('PIN debe tener 4 digitos numericos')
        return v

class ConsultaSaldoRequest(BaseModel):
    uid_tarjeta: str

def get_db_connection():
    return mysql.connector.connect(**DB_CONFIG)

@app.post("/buscar_usuario_por_ci")
async def buscar_usuario_por_ci(payload: dict):
    # payload: {"ci": "1234567"}
    ci = payload.get("ci")
    if not ci:
        raise HTTPException(status_code=400, detail="Falta CI")
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT id, nombre, saldo, activo FROM usuarios WHERE ci = %s", (ci,))
        user = cursor.fetchone()
        if not user:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        return {"id": user["id"], "nombre": user["nombre"], "saldo": float(user["saldo"]), "activo": bool(user["activo"])}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.post("/registrar_tarjeta")
async def registrar_tarjeta(request: RegistroTarjetaRequest):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        # acasaco CI o Id, por si acaso xd
        id_usuario = None
        if request.id_usuario:
            cursor.execute("SELECT id, activo FROM usuarios WHERE id = %s", (request.id_usuario,))
            u = cursor.fetchone()
            if not u:
                raise HTTPException(status_code=400, detail="El usuario no existe")
            if not u.get("activo", True):
                raise HTTPException(status_code=400, detail="Usuario inactivo")
            id_usuario = request.id_usuario
        elif request.ci:
            cursor.execute("SELECT id, activo FROM usuarios WHERE ci = %s", (request.ci,))
            u = cursor.fetchone()
            if not u:
                raise HTTPException(status_code=400, detail="El usuario no existe (CI no encontrado)")
            if not u.get("activo", True):
                raise HTTPException(status_code=400, detail="Usuario inactivo")
            id_usuario = u["id"]
        else:
            raise HTTPException(status_code=400, detail="Proveer id_usuario o ci")

        # Validar que UID no esté registrada
        cursor.execute("SELECT id FROM tarjetas WHERE uid = %s", (request.uid,))
        if cursor.fetchone():
            raise HTTPException(status_code=400, detail="La tarjeta ya está registrada")

        # Registrar tarjeta
        cursor.execute("""
            INSERT INTO tarjetas (uid, pin, id_usuario, fecha_registro)
            VALUES (%s, %s, %s, %s)
        """, (request.uid, request.pin, id_usuario, datetime.now()))

        conn.commit()
        return {"mensaje": "Tarjeta registrada exitosamente", "id_usuario": id_usuario}
    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.post("/transaccion")
async def realizar_transaccion(transaccion: TransaccionRequest):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        conn.start_transaction()

        # Verificar tarjeta y PIN y que esté activa
        cursor.execute("""
            SELECT t.id, t.uid, t.pin, t.id_usuario, t.activa
            FROM tarjetas t
            WHERE t.uid = %s
            FOR UPDATE
        """, (transaccion.uid_tarjeta,))
        tarjeta = cursor.fetchone()
        if not tarjeta:
            raise HTTPException(status_code=400, detail="Tarjeta no encontrada")
        if not tarjeta.get("activa", True):
            raise HTTPException(status_code=400, detail="Tarjeta inactiva")
        if tarjeta["pin"] != transaccion.pin:
            raise HTTPException(status_code=400, detail="PIN incorrecto")

        id_usuario = tarjeta["id_usuario"]

        # Bloquear fila usuario
        cursor.execute("SELECT id, saldo, activo FROM usuarios WHERE id = %s FOR UPDATE", (id_usuario,))
        usuario = cursor.fetchone()
        if not usuario:
            raise HTTPException(status_code=400, detail="Usuario no encontrado")
        if not usuario.get("activo", True):
            raise HTTPException(status_code=400, detail="Usuario inactivo")

        # Verificar saldo del usuario
        saldo_usuario = float(usuario["saldo"])
        if saldo_usuario < transaccion.monto:
            raise HTTPException(status_code=400, detail="Saldo insuficiente")

        # Bloquear fila tarjetero
        cursor.execute("SELECT id, saldo, activo FROM tarjeteros WHERE id = %s FOR UPDATE", (transaccion.id_tarjetero,))
        tarjetero = cursor.fetchone()
        if not tarjetero:
            raise HTTPException(status_code=400, detail="Tarjetero no encontrado")
        if not tarjetero.get("activo", True):
            raise HTTPException(status_code=400, detail="Tarjetero inactivo")

        # Actualizar saldos
        nuevo_saldo_usuario = round(saldo_usuario - transaccion.monto, 2)
        nuevo_saldo_tarjetero = round(float(tarjetero["saldo"]) + transaccion.monto, 2)

        cursor.execute("UPDATE usuarios SET saldo = %s WHERE id = %s", (nuevo_saldo_usuario, id_usuario))
        cursor.execute("UPDATE tarjeteros SET saldo = %s WHERE id = %s", (nuevo_saldo_tarjetero, transaccion.id_tarjetero))

        # Registrar transaccion
        cursor.execute("""
            INSERT INTO transacciones (id_tarjetero, id_usuario, monto, tipo, estado, fecha)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (transaccion.id_tarjetero, id_usuario, transaccion.monto, 'cobro', 'aprobada', datetime.now()))

        conn.commit()

        # Obtener nombre usuario para respuesta
        cursor.execute("SELECT nombre FROM usuarios WHERE id = %s", (id_usuario,))
        nombre_usuario = cursor.fetchone()["nombre"]

        return {
            "estado": "aprobado",
            "mensaje": "Transacción exitosa",
            "nuevo_saldo_usuario": nuevo_saldo_usuario,
            "nombre_usuario": nombre_usuario
        }
    except HTTPException as he:
        conn.rollback()
        raise he
    except Error as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

@app.get("/tarjetero/{id_tarjetero}")
async def obtener_info_tarjetero(id_tarjetero: int):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT * FROM tarjeteros WHERE id = %s", (id_tarjetero,))
        tarjetero = cursor.fetchone()

        cursor.execute("""
            SELECT t.monto, t.fecha, u.nombre as usuario
            FROM transacciones t
            JOIN usuarios u ON t.id_usuario = u.id
            WHERE t.id_tarjetero = %s
            ORDER BY t.fecha DESC
            LIMIT 5
        """, (id_tarjetero,))
        transacciones = cursor.fetchall()

        if not tarjetero:
            raise HTTPException(status_code=404, detail="Tarjetero no encontrado")

        return {
            "tarjetero": tarjetero,
            "ultimas_transacciones": transacciones
        }
    finally:
        cursor.close()
        conn.close()

@app.post("/consultar_saldo")
async def consultar_saldo(request: ConsultaSaldoRequest):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("""
            SELECT u.saldo, u.nombre
            FROM tarjetas t
            JOIN usuarios u ON t.id_usuario = u.id
            WHERE t.uid = %s
        """, (request.uid_tarjeta,))
        resultado = cursor.fetchone()

        if not resultado:
            raise HTTPException(status_code=404, detail="Tarjeta no encontrada")

        return {
            "saldo": float(resultado['saldo']),
            "nombre": resultado['nombre']
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cursor.close()
        conn.close()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
