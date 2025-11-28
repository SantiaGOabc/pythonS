import mysql.connector
import json
from fastapi import FastAPI, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Optional, Dict
from datetime import datetime, timedelta
from passlib.context import CryptContext
from jose import JWTError, jwt

# --- CONFIGURACIÓN GLOBAL ---
app = FastAPI(title="API Gateway para Pecera Inteligente", version="2.0.0")

# --- CONFIGURACIÓN CORS ---
origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000", 
    "http://localhost:8000",
    "http://127.0.0.1:8000",
    "http://10.224.78.202:8000",
    "http://10.224.78.202:8000",
    "*"
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# Configuración de la Base de Datos
db_config = {
    "host": "localhost",
    "user": "root",
    "password": "doremifasollasiDo123.",
    "database": "sistema_pecera"
}

# Configuración de Seguridad
SECRET_KEY = "tu_clave_ultra_secreta"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/token")

# --- MODELOS PYDANTIC ---

class MedicionData(BaseModel):
    temperatura: float
    nivel_agua_bajo: bool
    nivel_comida: int
    nivel_agua: int
    oxigeno_activo: bool

class ComandoRequest(BaseModel):
    accion: str

class ScheduleItem(BaseModel):
    day: str
    times: List[str]

class WeeklySchedule(BaseModel):
    schedule: List[ScheduleItem]
    dispositivo_id: Optional[int] = 1

# --- FUNCIONES DE UTILIDAD (MYSQL) CORREGIDAS ---

def get_db_connection():
    """Establece y retorna la conexión a la base de datos."""
    try:
        conn = mysql.connector.connect(**db_config)
        return conn
    except mysql.connector.Error as err:
        print(f" Error de conexión a MySQL: {err}")
        raise HTTPException(status_code=500, detail="Fallo de conexión a la base de datos.")

def ensure_database_setup():
    """Asegura que la base de datos esté correctamente configurada."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True)  # BUFFERED=True para evitar "Unread result"
    try:
        # Verificar si existe al menos un dispositivo
        cursor.execute("SELECT id FROM dispositivos LIMIT 1")
        dispositivo = cursor.fetchone()
        
        if not dispositivo:
            print(" No hay dispositivos, creando uno por defecto...")
            cursor.execute(
                "INSERT INTO dispositivos (id, nombre, ubicacion, ip) VALUES (1, 'Pecera Principal', 'Sala', '192.168.0.6')"
            )
        
        # Verificar si existe configuración para el dispositivo 1
        cursor.execute("SELECT dispositivo_id FROM configuracion WHERE dispositivo_id = 1")
        config = cursor.fetchone()
        
        if not config:
            print(" No hay configuración, creando una por defecto...")
            cursor.execute(
                "INSERT INTO configuracion (dispositivo_id, schedule_json) VALUES (1, '[]')"
            )
        
        conn.commit()
        print(" Configuración de base de datos verificada")
        
    except Exception as e:
        print(f" Error en ensure_database_setup: {e}")
        conn.rollback()
    finally:
        cursor.close()
        conn.close()

def get_dispositivo_id_by_ip(ip_address: str) -> int:
    """Obtiene el ID del dispositivo basado en la IP. Si no existe, retorna 1."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True, dictionary=True)  # BUFFERED=True
    try:
        cursor.execute("SELECT id FROM dispositivos WHERE ip = %s", (ip_address,))
        dispositivo = cursor.fetchone()
        
        if dispositivo:
            print(f" Dispositivo encontrado: ID {dispositivo['id']} para IP {ip_address}")
            return dispositivo['id']
        else:
            print(f" No se encontró dispositivo para IP {ip_address}, usando ID 1 por defecto")
            return 1
    except Exception as e:
        print(f" Error al buscar dispositivo por IP: {e}")
        return 1
    finally:
        cursor.close()
        conn.close()

def get_config(dispositivo_id: int = 1):
    """Obtiene la configuración para un dispositivo específico."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True, dictionary=True)  # BUFFERED=True
    try:
        cursor.execute(
            "SELECT schedule_json, comando_pendiente FROM configuracion WHERE dispositivo_id = %s", 
            (dispositivo_id,)
        )
        config = cursor.fetchone()
        # CONSUMIR TODOS LOS RESULTADOS RESTANTES
        while cursor.nextset():
            pass
        return config if config else {"schedule_json": "[]", "comando_pendiente": None}
    except Exception as e:
        print(f" Error al obtener configuración: {e}")
        return {"schedule_json": "[]", "comando_pendiente": None}
    finally:
        cursor.close()
        conn.close()

def save_config(schedule_json: str, dispositivo_id: int = 1):
    """Guarda la nueva programación semanal JSON para un dispositivo específico."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True)  # BUFFERED=True
    try:
        print(f" Guardando configuración para dispositivo {dispositivo_id}")
        
        # Verificar si existe la configuración para este dispositivo
        cursor.execute("SELECT dispositivo_id FROM configuracion WHERE dispositivo_id = %s", (dispositivo_id,))
        existing_config = cursor.fetchone()
        # CONSUMIR TODOS LOS RESULTADOS
        while cursor.nextset():
            pass
        
        if existing_config:
            # Actualizar configuración existente
            cursor.execute(
                "UPDATE configuracion SET schedule_json = %s WHERE dispositivo_id = %s", 
                (schedule_json, dispositivo_id)
            )
            print(f" Configuración actualizada para dispositivo {dispositivo_id}")
        else:
            # Insertar nueva configuración
            cursor.execute(
                "INSERT INTO configuracion (dispositivo_id, schedule_json) VALUES (%s, %s)", 
                (dispositivo_id, schedule_json)
            )
            print(f" Nueva configuración creada para dispositivo {dispositivo_id}")
            
        conn.commit()
        
    except Exception as e:
        print(f" Error al guardar configuración: {e}")
        conn.rollback()
        raise e
    finally:
        cursor.close()
        conn.close()

def save_command(accion: str, dispositivo_id: int = 1):
    """Guarda un comando pendiente y registra el evento en la BD para un dispositivo específico."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True)  # BUFFERED=True
    try:
        # 1. Guardar el comando pendiente
        cursor.execute(
            "UPDATE configuracion SET comando_pendiente = %s WHERE dispositivo_id = %s", 
            (accion, dispositivo_id)
        )
        # 2. Registrar el evento (Origen WEB)
        cursor.execute(
            "INSERT INTO eventos (dispositivo_id, tipo_evento, valor_asociado, origen) VALUES (%s, %s, %s, 'WEB')",
            (dispositivo_id, accion, "Comando manual activado")
        )
        conn.commit()
        print(f" Comando {accion} guardado para dispositivo {dispositivo_id}")
    except Exception as e:
        print(f" Error al guardar comando: {e}")
        conn.rollback()
    finally:
        cursor.close()
        conn.close()

def clear_command(comando_ejecutado: str, dispositivo_id: int = 1):
    """Limpia el comando pendiente después de que el ESP32 lo ha leído."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True)  
    try:
        cursor.execute(
            "UPDATE configuracion SET comando_pendiente = NULL WHERE dispositivo_id = %s AND comando_pendiente = %s", 
            (dispositivo_id, comando_ejecutado)
        )
        conn.commit()
        print(f"Comando {comando_ejecutado} limpiado para dispositivo {dispositivo_id}")
    except Exception as e:
        print(f"Error al limpiar comando: {e}")
        conn.rollback()
    finally:
        cursor.close()
        conn.close()

# --- FUNCIONES DE SEGURIDAD Y AUTENTICACIÓN ---

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    """Crea un JWT de acceso."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

def verify_password(plain_password, stored_password):
    return plain_password == stored_password

def verify_user(username: str, password: str):
    """Verifica credenciales contra la BD."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True, dictionary=True)  # BUFFERED=True
    try:
        cursor.execute(
            "SELECT id, username, password, dispositivo_id FROM usuarios WHERE username = %s", 
            (username,)
        )
        user = cursor.fetchone()
        # CONSUMIR TODOS LOS RESULTADOS
        while cursor.nextset():
            pass
    finally:
        cursor.close()
        conn.close()
    
    if user and verify_password(password, user["password"]):
        return user
    return None

async def get_current_user(token: str = Depends(oauth2_scheme)):
    """Verifica el token JWT y asegura que el usuario sea válido."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="No se pudieron validar las credenciales",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise credentials_exception
        
        # Obtener información adicional del usuario
        conn = get_db_connection()
        cursor = conn.cursor(buffered=True, dictionary=True)  # BUFFERED=True
        try:
            cursor.execute(
                "SELECT id, username, dispositivo_id FROM usuarios WHERE username = %s", 
                (username,)
            )
            user_info = cursor.fetchone()
            # CONSUMIR TODOS LOS RESULTADOS
            while cursor.nextset():
                pass
            if user_info:
                return user_info
        finally:
            cursor.close()
            conn.close()
            
        raise credentials_exception
    except JWTError:
        raise credentials_exception

# --- INICIALIZACIÓN AL ARRANCAR LA APLICACIÓN ---
@app.on_event("startup")
async def startup_event():
    """Asegura que la base de datos esté correctamente configurada al iniciar."""
    print("Iniciando verificación de base de datos...")
    ensure_database_setup()

# --- ENDPOINTS ---

@app.get("/api/db_status")
def check_db_connection():
    """Endpoint de diagnóstico para verificar la conexión a MySQL."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor(buffered=True)  # BUFFERED=True
        cursor.execute("SELECT COUNT(*) FROM dispositivos")
        result = cursor.fetchone()
        cursor.close()
        conn.close()
        return {
            "status": "ok", 
            "message": f"Conexión a MySQL exitosa. {result[0]} dispositivo(s) encontrado(s)."
        }
    except Exception as e:
        print(f"Fallo de conexión en DB_STATUS: {e}")
        raise HTTPException(
            status_code=500, 
            detail="Fallo crítico: No se pudo conectar a la base de datos."
        )

@app.post("/api/token") 
def login_for_access_token(form_data: OAuth2PasswordRequestForm = Depends()):
    """Endpoint para autenticar al usuario y obtener un token JWT."""
    user = verify_user(form_data.username, form_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario o contraseña incorrectos",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user["username"]}, expires_delta=access_token_expires
    )
    return {
        "access_token": access_token, 
        "token_type": "bearer",
        "dispositivo_id": user.get("dispositivo_id", 1)
    }

@app.post("/api/horarios")
async def save_weekly_schedule(
    schedule_data: WeeklySchedule, 
    current_user: dict = Depends(get_current_user)
):
    """Guarda la programación semanal de alimentación."""
    try:
        print(f"Recibiendo programación semanal: {schedule_data}")
        
        dispositivo_id = schedule_data.dispositivo_id or current_user.get("dispositivo_id", 1)
        print(f"Dispositivo ID para guardar: {dispositivo_id}")
        
        # Convertir a JSON string
        schedule_dict = schedule_data.dict()
        schedule_json_str = json.dumps(schedule_dict)
        print(f"JSON a guardar: {schedule_json_str}")
        
        save_config(schedule_json_str, dispositivo_id)

        return {
            "message": f"Programación semanal guardada con éxito para dispositivo {dispositivo_id}",
            "schedule": schedule_data.schedule
        }
        
    except Exception as e:
        print(f"Error crítico en /api/horarios: {e}")
        import traceback
        print(f"Traceback: {traceback.format_exc()}")
        raise HTTPException(
            status_code=500, 
            detail=f"Error interno del servidor: {str(e)}"
        )

@app.post("/api/comando")
async def send_manual_command(
    comando: ComandoRequest, 
    current_user: dict = Depends(get_current_user)
):
    """Guarda un comando manual pendiente para que el ESP32 lo ejecute."""
    if comando.accion not in ["ALIMENTAR", "OXIGENO_ON", "OXIGENO_OFF", "RELLENAR"]:
        raise HTTPException(status_code=400, detail="Comando inválido")
    
    dispositivo_id = current_user.get("dispositivo_id", 1)
    save_command(comando.accion, dispositivo_id)
    
    return {
        "message": f"Comando '{comando.accion}' guardado para dispositivo {dispositivo_id}. El ESP32 lo ejecutará en el siguiente ciclo."
    }

@app.get("/api/historial")
async def get_history(current_user: dict = Depends(get_current_user)):
    """Obtiene las últimas 50 mediciones de sensores del dispositivo del usuario."""
    dispositivo_id = current_user.get("dispositivo_id", 1)
    
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True, dictionary=True)  # BUFFERED=True
    try:
        cursor.execute(
            "SELECT fecha, temperatura, nivel_agua_bajo, nivel_comida_cm, nivel_agua_superficial_cm, bomba_oxigeno_activa FROM mediciones WHERE dispositivo_id = %s ORDER BY fecha DESC LIMIT 50",
            (dispositivo_id,)
        )
        data = cursor.fetchall()
        # CONSUMIR TODOS LOS RESULTADOS
        while cursor.nextset():
            pass
        return data[::-1]
    except Exception as e:
        print(f"Error al obtener historial: {e}")
        return []
    finally:
        cursor.close()
        conn.close()

# --- ENDPOINT DE REPORTE (ESP32) ---

@app.post("/api/reportar")
async def reportar_datos_y_obtener_configuracion(data: MedicionData, request: Request):
    """
    Endpoint usado por el ESP32 para:
    1. Enviar las últimas mediciones de sensores.
    2. Recibir el comando pendiente y la programación semanal.
    """
    
    # Obtener IP del cliente (ESP32)
    client_ip = request.client.host
    print(f"Reporte recibido desde IP: {client_ip}")
    
    # Determinar dispositivo_id basado en IP (siempre retorna un entero)
    dispositivo_id = get_dispositivo_id_by_ip(client_ip)
    print(f" Usando dispositivo_id: {dispositivo_id}")

    # 1. Guardar la medición
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True)  # BUFFERED=True
    try:
        print(f" Guardando medición para dispositivo_id: {dispositivo_id}")
        
        # Verificar que dispositivo_id es un entero válido
        if not isinstance(dispositivo_id, int) or dispositivo_id <= 0:
            print(f" dispositivo_id inválido: {dispositivo_id}, usando 1 por defecto")
            dispositivo_id = 1
        
        cursor.execute(
            "INSERT INTO mediciones (dispositivo_id, temperatura, nivel_agua_bajo, nivel_comida_cm, nivel_agua_superficial_cm, bomba_oxigeno_activa) VALUES (%s, %s, %s, %s, %s, %s)",
            (dispositivo_id, data.temperatura, data.nivel_agua_bajo, data.nivel_comida, data.nivel_agua, data.oxigeno_activo)
        )
        
        # Registrar evento de reporte
        cursor.execute(
            "INSERT INTO eventos (dispositivo_id, tipo_evento, valor_asociado, origen) VALUES (%s, %s, %s, 'ESP32')",
            (dispositivo_id, "REPORTE", f"Temp: {data.temperatura:.1f}°C",)
        )
        
        conn.commit()
        print("Medición y evento guardados correctamente")
        
    except Exception as e:
        print(f" Error CRÍTICO al guardar medición: {e}")
        # Información de debug adicional
        print(f"Valores intentados: dispositivo_id={dispositivo_id} (tipo: {type(dispositivo_id)})")
        print(f"Conexión a BD: {db_config['host']}, DB: {db_config['database']}")
        conn.rollback()
    finally:
        cursor.close()
        conn.close()

    # 2. Obtener la configuración y el comando pendiente
    config = get_config(dispositivo_id)
    comando = config.get("comando_pendiente", "NINGUNO")
    
    # 3. Limpiar el comando pendiente
    if comando != "NINGUNO" and comando is not None:
        clear_command(comando, dispositivo_id)

    # 4. Retornar la configuración
    return {
        "horarios": config.get("schedule_json", "[]"), 
        "comando": comando if comando else "NINGUNO",
        "dispositivo_id": dispositivo_id
    }

@app.get("/api/dispositivos")
async def get_dispositivos(current_user: dict = Depends(get_current_user)):
    """Obtiene la lista de dispositivos disponibles."""
    conn = get_db_connection()
    cursor = conn.cursor(buffered=True, dictionary=True)
    try:
        cursor.execute("SELECT id, nombre, ubicacion, ip FROM dispositivos")
        dispositivos = cursor.fetchall()
        while cursor.nextset():
            pass
        return dispositivos
    except Exception as e:
        print(f"Error al obtener dispositivos: {e}")
        return []
    finally:
        cursor.close()
        conn.close()