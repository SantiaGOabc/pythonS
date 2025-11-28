#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h> 
#include <OneWire.h>
#include <DallasTemperature.h>
#include <ESP32Servo.h>
#include <time.h>

// --- CONFIGURACIÓN DE RED Y SERVIDOR ---
const char* WIFI_SSID = "FLIA RIVERO";
const char* WIFI_PASS = "17030522";
const char* SERVER_URL = "http://192.168.0.4:8000/api/reportar"; 

// --- PINES ---
#define PIN_NIVEL_BAJO 35
#define PIN_TEMP 4
#define PIN_BOMBA_RELLENO 25
#define PIN_BOMBA_OXIGENO 26
#define PIN_SERVO 27
#define PIN_TRIG_COMIDA 14
#define PIN_ECHO_COMIDA 12
#define PIN_TRIG_AGUA 18
#define PIN_ECHO_AGUA 19
#define LED_STATUS 33
#define LED_ALERTA 2

// --- CONSTANTES DE TIEMPO Y LÓGICA ---
const long GMT_OFFSET = -4 * 3600;
const int DAYLIGHT_OFFSET = 0;
const unsigned long INTERVALO_REPORTE = 5000;
const int TIEMPO_ALIMENTACION_MS = 1000;
const int TIEMPO_RELLENO_MS = 8000;
const unsigned long TIEMPO_OXIGENO_ON = 120000;
const unsigned long TIEMPO_OXIGENO_OFF = 180000;

// --- OBJETOS ---
OneWire oneWire(PIN_TEMP);
DallasTemperature sensors(&oneWire);
Servo servoCompuerta;

// --- VARIABLES DE ESTADO ---
unsigned long ultimaVezReporte = 0;
unsigned long ultimoCambioOxigeno = 0;
bool estadoOxigeno = false;
String horariosAlimentacion = "[]";
String ultimaHoraAlimentacion = "";
int dispositivoId = 1;

// Estructura para almacenar estado actual
struct EstadoSistema {
  float temperatura;
  bool nivelBajo;
  int distanciaComida;
  int distanciaAgua;
} estado;

void setup() {
  Serial.begin(115200);
  
  // Configurar Pines
  pinMode(PIN_NIVEL_BAJO, INPUT);
  pinMode(PIN_BOMBA_RELLENO, OUTPUT);
  pinMode(PIN_BOMBA_OXIGENO, OUTPUT);
  pinMode(LED_STATUS, OUTPUT);
  pinMode(LED_ALERTA, OUTPUT);
  pinMode(PIN_TRIG_COMIDA, OUTPUT);
  pinMode(PIN_ECHO_COMIDA, INPUT);
  pinMode(PIN_TRIG_AGUA, OUTPUT);
  pinMode(PIN_ECHO_AGUA, INPUT);
  
  // Inicializar actuadores
  digitalWrite(PIN_BOMBA_RELLENO, LOW);
  digitalWrite(PIN_BOMBA_OXIGENO, LOW);
  servoCompuerta.attach(PIN_SERVO);
  servoCompuerta.write(0);

  sensors.begin();

  // Conectar WiFi y configurar hora NTP
  conectarWiFi();
  configTime(GMT_OFFSET, DAYLIGHT_OFFSET, "pool.ntp.org");
  Serial.println("Sistema Iniciado. Preparado para reportar.");
}

void loop() {
  // 1. Reconexión WiFi si se cae
  if (WiFi.status() != WL_CONNECTED) {
    conectarWiFi();
    return;
  }

  // 2. Gestión de Oxigeno (Independiente y NO BLOQUEANTE)
  gestionarOxigeno();
  
  // 3. Control de Relleno (Prioridad Alta)
  controlarRellenoAgua();

  // 4. Ciclo de Reporte y Comandos (cada 5s)
  if (millis() - ultimaVezReporte >= INTERVALO_REPORTE) {
    
    leerSensores();
    enviarDatosYRecibirComandos();
    verificarHorariosAutomaticos();
    verificarAlertasVisuales();
    
    ultimaVezReporte = millis();
  }
}

// --- LÓGICA DE CONTROL ---

void enviarDatosYRecibirComandos() {
  HTTPClient http;
  http.begin(SERVER_URL);
  http.addHeader("Content-Type", "application/json");

  // Crear JSON para enviar (MUCHO MÁS SIMPLE)
  StaticJsonDocument<512> docEnvio;
  docEnvio["temperatura"] = estado.temperatura;
  docEnvio["nivel_agua_bajo"] = estado.nivelBajo ? true : false;
  docEnvio["nivel_comida"] = estado.distanciaComida;
  docEnvio["nivel_agua"] = estado.distanciaAgua;
  docEnvio["oxigeno_activo"] = estadoOxigeno ? true : false;
  // ¡NO ENVIAMOS TOKEN! El servidor detectará por IP

  String jsonString;
  serializeJson(docEnvio, jsonString);

  int httpResponseCode = http.POST(jsonString);

  if (httpResponseCode > 0) {
    String response = http.getString();
    Serial.println("API Status: OK");
    
    // Procesar respuesta del servidor
    StaticJsonDocument<512> docResp;
    DeserializationError error = deserializeJson(docResp, response);

    if (!error) {
      // 1. Actualizar Horarios (para control automático)
      const char* horarios = docResp["horarios"];
      horariosAlimentacion = String(horarios);

      // 2. Actualizar dispositivo ID si viene en la respuesta
      if (docResp.containsKey("dispositivo_id")) {
        dispositivoId = docResp["dispositivo_id"];
        Serial.println("Dispositivo ID: " + String(dispositivoId));
      }

      // 3. Ejecutar Comandos (prioridad alta, activados por el usuario web)
      const char* comando = docResp["comando"];
      ejecutarComando(String(comando));
    }
  } else {
    Serial.printf("Error POST: %d\n", httpResponseCode);
  }
  http.end();
}

void ejecutarComando(String cmd) {
  if (cmd == "NINGUNO") return;
  
  Serial.println("--- COMANDO REMOTO: " + cmd + " ---");
  
  if (cmd == "ALIMENTAR") {
    alimentarPeces();
  } 
  else if (cmd == "RELLENAR") {
    activarRelleno(TIEMPO_RELLENO_MS);
  }
  else if (cmd == "OXIGENO_ON") {
    digitalWrite(PIN_BOMBA_OXIGENO, HIGH);
    estadoOxigeno = true;
    ultimoCambioOxigeno = millis();
  }
  else if (cmd == "OXIGENO_OFF") {
    digitalWrite(PIN_BOMBA_OXIGENO, LOW);
    estadoOxigeno = false;
    ultimoCambioOxigeno = millis();
  }
}

void verificarHorariosAutomaticos() {
  // Si no hay horarios configurados, no hacer nada
  if (horariosAlimentacion == "[]" || horariosAlimentacion.length() == 0) {
    return;
  }

  struct tm timeinfo;
  if(!getLocalTime(&timeinfo)) return;

  char timeStr[6];
  strftime(timeStr, sizeof(timeStr), "%H:%M", &timeinfo);
  String horaActual = String(timeStr);

  if (horaActual == ultimaHoraAlimentacion) return;

  // Parsear JSON de horarios
  StaticJsonDocument<512> doc;
  DeserializationError error = deserializeJson(doc, horariosAlimentacion);
  
  if (error) {
    Serial.println("Error parseando horarios JSON");
    return;
  }

  // Obtener día actual en español
  char dayStr[20];
  strftime(dayStr, sizeof(dayStr), "%A", &timeinfo);
  String diaActual = convertirDiaInglesAEspanol(dayStr);

  // Buscar el día actual en la programación
  JsonArray scheduleArray = doc["schedule"];
  for (JsonObject item : scheduleArray) {
    const char* day = item["day"];
    if (String(day) == diaActual) {
      JsonArray times = item["times"];
      for (JsonString time : times) {
        if (String(time.c_str()) == horaActual) {
          alimentarPeces();
          ultimaHoraAlimentacion = horaActual;
          Serial.println("ALIMENTACION AUTOMATICA: " + horaActual);
          return;
        }
      }
    }
  }
}

String convertirDiaInglesAEspanol(String diaIngles) {
  diaIngles.toLowerCase();
  if (diaIngles == "monday") return "Lunes";
  if (diaIngles == "tuesday") return "Martes";
  if (diaIngles == "wednesday") return "Miércoles";
  if (diaIngles == "thursday") return "Jueves";
  if (diaIngles == "friday") return "Viernes";
  if (diaIngles == "saturday") return "Sábado";
  if (diaIngles == "sunday") return "Domingo";
  return diaIngles;
}

void gestionarOxigeno() {
  unsigned long tiempoActual = millis();
  unsigned long duracion = estadoOxigeno ? TIEMPO_OXIGENO_ON : TIEMPO_OXIGENO_OFF; 

  if (tiempoActual - ultimoCambioOxigeno >= duracion) {
    estadoOxigeno = !estadoOxigeno;
    digitalWrite(PIN_BOMBA_OXIGENO, estadoOxigeno ? HIGH : LOW);
    ultimoCambioOxigeno = tiempoActual;
    Serial.printf("OXIGENO: %s\n", estadoOxigeno ? "ON" : "OFF");
  }
}

void controlarRellenoAgua() {
  if (estado.nivelBajo) {
    Serial.println("RELLENO AUTOMATICO: NIVEL BAJO");
    activarRelleno(TIEMPO_RELLENO_MS);
  }
}

void activarRelleno(int duration_ms) {
    digitalWrite(PIN_BOMBA_RELLENO, HIGH);
    digitalWrite(LED_STATUS, HIGH);
    delay(duration_ms); 
    digitalWrite(PIN_BOMBA_RELLENO, LOW);
    digitalWrite(LED_STATUS, LOW);
    Serial.println("RELLENO: COMPLETO");
}

void alimentarPeces() {
  Serial.println("ALIMENTANDO PECES...");
  servoCompuerta.write(90);
  delay(TIEMPO_ALIMENTACION_MS);
  servoCompuerta.write(0);
}

void verificarAlertasVisuales() {
  if (estado.temperatura > 28.0 || estado.temperatura < 18.0) {
    digitalWrite(LED_ALERTA, !digitalRead(LED_ALERTA));
  }
  else if (estado.distanciaComida > 13 && estado.distanciaComida != -1) {
    digitalWrite(LED_ALERTA, HIGH);
  } 
  else {
    digitalWrite(LED_ALERTA, LOW);
  }
}

// --- LECTURA DE SENSORES ---

void leerSensores() {
  sensors.requestTemperatures();
  float temp = sensors.getTempCByIndex(0);
  estado.temperatura = (temp == DEVICE_DISCONNECTED_C || temp == -127.0) ? 0.0 : temp;
  
  int valAgua = analogRead(PIN_NIVEL_BAJO);
  estado.nivelBajo = (valAgua < 1500);
  
  estado.distanciaComida = leerUltrasonico(PIN_TRIG_COMIDA, PIN_ECHO_COMIDA);
  estado.distanciaAgua = leerUltrasonico(PIN_TRIG_AGUA, PIN_ECHO_AGUA);
  
  Serial.printf("T:%.1f | Bajo:%s | Comida:%d | Agua:%d | DispID:%d\n", 
    estado.temperatura, estado.nivelBajo ? "SI" : "NO", 
    estado.distanciaComida, estado.distanciaAgua, dispositivoId);
}

int leerUltrasonico(int trig, int echo) {
  digitalWrite(trig, LOW); delayMicroseconds(2);
  digitalWrite(trig, HIGH); delayMicroseconds(10);
  digitalWrite(trig, LOW);
  long duracion = pulseIn(echo, HIGH, 30000); 
  if (duracion == 0) return -1;
  int distancia = duracion * 0.034 / 2;
  return (distancia > 500 || distancia < 2) ? -1 : distancia;
}

// --- CONEXIONES ---

void conectarWiFi() {
  if (WiFi.status() == WL_CONNECTED) {
    digitalWrite(LED_STATUS, HIGH);
    return;
  }
  
  digitalWrite(LED_STATUS, LOW);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Conectando WiFi");
  int intentos = 0;
  while (WiFi.status() != WL_CONNECTED && intentos < 30) {
    delay(500);
    Serial.print(".");
    intentos++;
  }
  if (WiFi.status() == WL_CONNECTED) {
    Serial.println(" OK");
    Serial.print("IP Local: ");
    Serial.println(WiFi.localIP());
    digitalWrite(LED_STATUS, HIGH);
  } else {
    Serial.println(" FALLO");
    digitalWrite(LED_STATUS, LOW);
  }
}