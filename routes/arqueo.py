from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from models import db, Sale, SalePayment, ArqueoCaja, Expense
from decorators import admin_required
from datetime import datetime, date
from decimal import Decimal
import re
import pytz
from utils import safe_int, safe_float, safe_decimal

arqueo_bp = Blueprint('arqueo_bp', __name__)

def obtener_hora_bogota():
    return datetime.now(pytz.timezone('America/Bogota')).replace(tzinfo=None)

def es_detalle_celular(detalle):
    if not detalle or not detalle.producto:
        return False
    t_inv = (detalle.producto.tipo_inventario or '').lower()
    sub_ext = (detalle.producto.subtipo_externo or '').lower()
    return t_inv == 'celulares' or (t_inv == 'externos' and sub_ext == 'celular')


def desglosar_venta_por_tipo(venta):
    """Separa una venta (incluyendo 'mixto') en montos exactos para Accesorios y Celulares."""
    total_ef = Decimal('0')
    total_tr = Decimal('0')
    if venta.pagos:
        for p in venta.pagos:
            if (p.metodo_pago or '').lower() == 'efectivo':
                total_ef += Decimal(str(p.monto or 0))
            else:
                total_tr += Decimal(str(p.monto or 0))
    else:
        if (venta.metodo_pago or '').lower() == 'efectivo':
            total_ef = Decimal(str(venta.monto_total or 0))
        elif (venta.metodo_pago or '').lower() in ['transferencia', 'nequi', 'bancolombia', 'daviplata']:
            total_tr = Decimal(str(venta.monto_total or 0))

    tipo = getattr(venta, 'tipo_venta', 'general') or 'general'
    uds_cel = sum((d.cantidad_vendida or 1) for d in venta.detalles if es_detalle_celular(d))

    if tipo == 'general':
        return {
            'efectivo_acc': total_ef, 'transf_acc': total_tr, 'total_acc': total_ef + total_tr,
            'efectivo_cel': Decimal('0'), 'transf_cel': Decimal('0'), 'total_cel': Decimal('0'),
            'uds_cel': 0,
        }
    if tipo == 'celulares':
        uds = uds_cel if uds_cel > 0 else (sum((d.cantidad_vendida or 1) for d in venta.detalles) if venta.detalles else 1)
        return {
            'efectivo_acc': Decimal('0'), 'transf_acc': Decimal('0'), 'total_acc': Decimal('0'),
            'efectivo_cel': total_ef, 'transf_cel': total_tr, 'total_cel': total_ef + total_tr,
            'uds_cel': uds,
        }

    sub_cel = sum((Decimal(str(d.precio_venta_final or 0)) * (d.cantidad_vendida or 1)) for d in venta.detalles if es_detalle_celular(d))
    sub_acc = sum((Decimal(str(d.precio_venta_final or 0)) * (d.cantidad_vendida or 1)) for d in venta.detalles if not es_detalle_celular(d))
    retoma = Decimal(str(venta.monto_retoma or 0))

    net_cel = max(Decimal('0'), sub_cel - retoma)
    rem_ret = max(Decimal('0'), retoma - sub_cel)
    net_acc = max(Decimal('0'), sub_acc - rem_ret)
    total_neto = total_ef + total_tr

    if total_neto <= 0:
        return {
            'efectivo_acc': Decimal('0'), 'transf_acc': Decimal('0'), 'total_acc': Decimal('0'),
            'efectivo_cel': Decimal('0'), 'transf_cel': Decimal('0'), 'total_cel': Decimal('0'),
            'uds_cel': uds_cel,
        }

    denom = net_cel + net_acc
    ratio_cel = (net_cel / denom) if denom > 0 else Decimal('0')
    target_cel = min(total_neto, net_cel)

    ef_cel = min(total_ef, (total_ef * ratio_cel).quantize(Decimal('1')))
    tr_cel = target_cel - ef_cel
    if tr_cel > total_tr:
        tr_cel = total_tr
        ef_cel = target_cel - tr_cel
    elif tr_cel < 0:
        tr_cel = Decimal('0')
        ef_cel = min(total_ef, target_cel)

    ef_acc = total_ef - ef_cel
    tr_acc = total_tr - tr_cel

    return {
        'efectivo_acc': ef_acc, 'transf_acc': tr_acc, 'total_acc': ef_acc + tr_acc,
        'efectivo_cel': ef_cel, 'transf_cel': tr_cel, 'total_cel': ef_cel + tr_cel,
        'uds_cel': uds_cel,
    }


def calcular_totales_dia(ventas_del_dia):
    """Calcula los totales de efectivo y transferencias del día para Accesorios (desglosando ventas mixtas)."""
    total_efectivo = Decimal('0')
    total_transferencia = Decimal('0')

    for v in ventas_del_dia:
        d = desglosar_venta_por_tipo(v)
        total_efectivo += d['efectivo_acc']
        total_transferencia += d['transf_acc']

    return total_efectivo, total_transferencia

def procesar_unidades_por_prefijo(ventas, prefijo):
    """
    Calcula las unidades <PREFIJO>x15, <PREFIJO>x10, etc. EXCLUSIVAMENTE para el inventario de Accesorios (Tienda).
    Ignora por completo cualquier celular propio, celular externo o producto de bodega.
    """
    desglose = []
    total_general = Decimal('0')
    prefijo_esc = re.escape(prefijo)
    patron_con_num = re.compile(rf'\b{prefijo_esc}\s*x?\s*(\d+)\b', re.IGNORECASE)
    patron_con_num_alt = re.compile(rf'{prefijo_esc}\s*x?(\d+)', re.IGNORECASE)
    patron_aislado = re.compile(rf'\b{prefijo_esc}\b', re.IGNORECASE)
    
    for v in ventas:
        if getattr(v, 'tipo_venta', 'general') == 'celulares':
            continue
        for detalle in v.detalles:
            # Solo procesar productos del inventario de Accesorios ('tienda') o accesorios externos
            if detalle.producto:
                t_inv = (detalle.producto.tipo_inventario or 'tienda').lower()
                sub_ext = (detalle.producto.subtipo_externo or '').lower()
                if t_inv == 'celulares' or t_inv == 'bodega' or (t_inv == 'externos' and sub_ext == 'celular'):
                    continue
                nombre = detalle.producto.nombre or ""
            elif detalle.nombre_manual:
                nombre = detalle.nombre_manual
            else:
                continue
                
            subcategoria = ""
            if detalle.variante:
                subcategoria = detalle.variante.nombre_variante or ""
            
            # Buscar el patrón '<PREFIJO>', opcionalmente con espacio y/o 'x', seguido de un número (ej. CHx15, USAx10)
            match_nombre = patron_con_num.search(nombre) or patron_con_num_alt.search(nombre)
            match_sub = patron_con_num.search(subcategoria) or patron_con_num_alt.search(subcategoria)
            
            valor_extraido = None
            error_formato = False
            
            # Prioridad: nombre del producto o subcategoría
            if match_nombre:
                try:
                    valor_extraido = int(match_nombre.group(1))
                except ValueError:
                    error_formato = True
            elif match_sub:
                try:
                    valor_extraido = int(match_sub.group(1))
                except ValueError:
                    error_formato = True
            else:
                # Si se detecta la sigla aislada pero sin número válido después
                if patron_aislado.search(nombre) or patron_aislado.search(subcategoria):
                    error_formato = True
            
            if valor_extraido is not None:
                valor_unitario = valor_extraido * 1000
                cantidad = detalle.cantidad_vendida
                subtotal = Decimal(str(valor_unitario * cantidad))
                
                desglose.append({
                    'nombre': f"{nombre} ({subcategoria})" if subcategoria else nombre,
                    'cantidad': cantidad,
                    'valor_unitario': valor_unitario,
                    'subtotal': subtotal,
                    'error': False
                })
                total_general += subtotal
            elif error_formato:
                desglose.append({
                    'nombre': f"{nombre} ({subcategoria})" if subcategoria else nombre,
                    'cantidad': detalle.cantidad_vendida,
                    'valor_unitario': 0,
                    'subtotal': Decimal('0'),
                    'error': 'Error de formato en descripción'
                })
                
    return desglose, total_general

def procesar_unidades_ch(ventas):
    return procesar_unidades_por_prefijo(ventas, 'CH')

def procesar_unidades_usa(ventas):
    return procesar_unidades_por_prefijo(ventas, 'USA')

def procesar_celulares(ventas):
    total_celulares = Decimal('0')
    for v in ventas:
        for detalle in v.detalles:
            if detalle.producto and detalle.producto.tipo_inventario == 'celulares':
                if detalle.variant_id and detalle.variante:
                    costo = detalle.variante.precio_costo or 0
                else:
                    costo = detalle.producto.precio_costo or 0
                total_celulares += Decimal(str(costo * detalle.cantidad_vendida))
    return total_celulares

@arqueo_bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
def nuevo():
    # Obtener fecha de la URL o usar hoy
    fecha_str = request.args.get('fecha', obtener_hora_bogota().strftime('%Y-%m-%d'))
    try:
        fecha_seleccionada = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except ValueError:
        fecha_seleccionada = obtener_hora_bogota().date()
        fecha_str = fecha_seleccionada.strftime('%Y-%m-%d')

    # Calcular ventas del día usando rango exacto Hora Colombia (UTC-5: 00:00:00 a 23:59:59)
    inicio_dt = datetime.combine(fecha_seleccionada, datetime.min.time())
    fin_dt = datetime.combine(fecha_seleccionada, datetime.max.time())
    ventas_del_dia = Sale.query.filter(
        Sale.fecha_venta >= inicio_dt,
        Sale.fecha_venta <= fin_dt,
        Sale.tipo_venta.in_(['general', 'mixto'])
    ).all()
    total_efectivo, total_transferencia = calcular_totales_dia(ventas_del_dia)

    # Calcular gastos automáticos del día
    gastos_diarios_registros = Expense.query.filter(
        Expense.fecha_gasto >= inicio_dt,
        Expense.fecha_gasto <= fin_dt,
        Expense.tipo_gasto == 'Gasto Diario'
    ).all()
    gastos_automaticos = Decimal(str(sum(g.monto for g in gastos_diarios_registros))) if gastos_diarios_registros else Decimal('0.00')
    gastos_efectivo_dia = Decimal(str(sum(g.monto for g in gastos_diarios_registros if (g.metodo_pago or 'efectivo') == 'efectivo'))) if gastos_diarios_registros else Decimal('0.00')

    # Calcular gastos por productos externos del día
    gastos_externos_registros = Expense.query.filter(
        Expense.fecha_gasto >= inicio_dt,
        Expense.fecha_gasto <= fin_dt,
        Expense.categoria == 'Pago Prod. Externo'
    ).all()
    gastos_externos = Decimal(str(sum(g.monto for g in gastos_externos_registros))) if gastos_externos_registros else Decimal('0.00')

    # Lista de gastos del día para desplegar en detalle
    gastos_del_dia_lista = Expense.query.filter(
        Expense.fecha_gasto >= inicio_dt,
        Expense.fecha_gasto <= fin_dt
    ).order_by(Expense.fecha_gasto.asc()).all()

    # Verificar si ya existe un arqueo GLOBAL para esa fecha (unificado para todos los usuarios)
    arqueo_existente = ArqueoCaja.query.filter_by(fecha_arqueo=fecha_seleccionada, tipo_arqueo='general').first()

    if request.method == 'POST':
        # Doble verificación en el backend para evitar duplicados por concurrencia
        if ArqueoCaja.query.filter_by(fecha_arqueo=fecha_seleccionada, tipo_arqueo='general').first():
            flash('Ya existe un arqueo cerrado para esta fecha. No se puede duplicar.', 'warning')
            return redirect(url_for('arqueo_bp.reporte', fecha_inicio=fecha_str, fecha_fin=fecha_str))

        base_inicial = safe_decimal(request.form.get('base_inicial'), Decimal('0.00'))
        efectivo_fisico_contado = safe_decimal(request.form.get('efectivo_fisico_contado'), Decimal('0.00'))
        
        # Recalcular gastos automáticos por seguridad en el backend
        gastos_recalculados = Expense.query.filter(
            Expense.fecha_gasto >= inicio_dt,
            Expense.fecha_gasto <= fin_dt,
            Expense.tipo_gasto == 'Gasto Diario'
        ).all()
        gastos_del_dia = Decimal(str(sum(g.monto for g in gastos_recalculados))) if gastos_recalculados else Decimal('0.00')
        gastos_efectivo_rec = Decimal(str(sum(g.monto for g in gastos_recalculados if (g.metodo_pago or 'efectivo') == 'efectivo'))) if gastos_recalculados else Decimal('0.00')
        total_ch_dia = procesar_unidades_ch(ventas_del_dia)[1]
        total_usa_dia = procesar_unidades_usa(ventas_del_dia)[1]

        efectivo_esperado_caja = (base_inicial + total_efectivo) - gastos_efectivo_rec - total_ch_dia - total_usa_dia
        diferencia_efectivo = efectivo_fisico_contado - efectivo_esperado_caja
        
        observaciones_gastos = request.form.get('observaciones_gastos', '').strip()

        nuevo_arqueo = ArqueoCaja(
            vendedor_id=current_user.id,
            fecha_arqueo=fecha_seleccionada,
            base_inicial=base_inicial,
            gastos_del_dia=gastos_del_dia,
            observaciones_gastos=observaciones_gastos,
            total_efectivo_sistema=total_efectivo,
            total_transferencia_sistema=total_transferencia,
            total_unidades_ch=total_ch_dia,
            total_unidades_usa=total_usa_dia,
            total_celulares=Decimal('0.00'), # Ya no aplica al general
            efectivo_fisico_contado=efectivo_fisico_contado,
            diferencia_efectivo=diferencia_efectivo,
            tipo_arqueo='general'
        )

        try:
            db.session.add(nuevo_arqueo)
            db.session.commit()
            flash('Arqueo de caja guardado exitosamente.', 'success')
            return redirect(url_for('arqueo_bp.reporte', fecha_inicio=fecha_str, fecha_fin=fecha_str))
        except Exception as e:
            db.session.rollback()
            flash('Ocurrió un error al guardar el arqueo de caja.', 'danger')

    return render_template(
        'arqueo/form.html',
        fecha=fecha_str,
        total_efectivo=total_efectivo,
        total_transferencia=total_transferencia,
        arqueo_existente=arqueo_existente,
        gastos_automaticos=gastos_automaticos,
        gastos_externos=gastos_externos,
        gastos_del_dia_lista=gastos_del_dia_lista,
        ventas_del_dia=ventas_del_dia,
        total_general_ch=procesar_unidades_ch(ventas_del_dia)[1],
        total_general_usa=procesar_unidades_usa(ventas_del_dia)[1],
        total_celulares=Decimal('0.00')
    )

@arqueo_bp.route('/reporte', methods=['GET'])
@login_required
def reporte():
    fecha_inicio_str = request.args.get('fecha_inicio', obtener_hora_bogota().strftime('%Y-%m-%d'))
    fecha_fin_str = request.args.get('fecha_fin', obtener_hora_bogota().strftime('%Y-%m-%d'))

    try:
        fecha_inicio = datetime.strptime(fecha_inicio_str, '%Y-%m-%d').date()
        fecha_fin = datetime.strptime(fecha_fin_str, '%Y-%m-%d').date()
    except ValueError:
        fecha_inicio = obtener_hora_bogota().date()
        fecha_fin = obtener_hora_bogota().date()

    # BLOQUEO DE SEGURIDAD: Los vendedores no pueden ver días anteriores
    if current_user.rol != 'admin':
        hoy = obtener_hora_bogota().date()
        fecha_inicio = hoy
        fecha_fin = hoy
        fecha_inicio_str = hoy.strftime('%Y-%m-%d')
        fecha_fin_str = hoy.strftime('%Y-%m-%d')

    # Arqueo unificado: todos los usuarios ven los mismos arqueos (ya no se filtra por vendedor)
    query = ArqueoCaja.query.filter(
        ArqueoCaja.fecha_arqueo >= fecha_inicio,
        ArqueoCaja.fecha_arqueo <= fecha_fin,
        ArqueoCaja.tipo_arqueo == 'general'
    )

    arqueos = query.order_by(ArqueoCaja.fecha_arqueo.desc()).all()

    # Cálculos globales para el reporte
    resumen = {
        'total_base': sum(a.base_inicial for a in arqueos),
        'total_efectivo': sum(a.total_efectivo_sistema for a in arqueos),
        'total_transferencia': sum(a.total_transferencia_sistema for a in arqueos),
        'total_gastos': sum(a.gastos_del_dia for a in arqueos)
    }
    
    resumen['total_unidades_ch'] = sum(a.total_unidades_ch for a in arqueos)
    resumen['total_unidades_usa'] = sum((a.total_unidades_usa or 0) for a in arqueos)
    resumen['total_celulares'] = sum(a.total_celulares for a in arqueos)
    
    # Calcular los gastos por productos externos en este rango de fechas
    gastos_externos_query = Expense.query.filter(
        db.func.date(Expense.fecha_gasto) >= fecha_inicio,
        db.func.date(Expense.fecha_gasto) <= fecha_fin,
        Expense.categoria == 'Pago Prod. Externo'
    ).all()
    resumen['total_gastos_externos'] = sum(g.monto for g in gastos_externos_query)
    
    resumen['total_recaudado_bruto'] = resumen['total_efectivo'] + resumen['total_transferencia']
    # Restar Unidades CH, USA, Celulares y TOTAL DE GASTOS de la venta neta (Los gastos externos ya están incluidos en total_gastos si se registran como Gasto Diario)
    resumen['total_recaudado_neto'] = resumen['total_recaudado_bruto'] - resumen['total_unidades_ch'] - resumen['total_unidades_usa'] - resumen['total_celulares'] - resumen['total_gastos']
    
    # Calcular los gastos que fueron pagados en EFECTIVO
    gastos_efectivo_query = Expense.query.filter(
        db.func.date(Expense.fecha_gasto) >= fecha_inicio,
        db.func.date(Expense.fecha_gasto) <= fecha_fin,
        Expense.tipo_gasto == 'Gasto Diario',
        Expense.metodo_pago == 'efectivo'
    ).all()
    resumen['total_gastos_efectivo'] = sum(g.monto for g in gastos_efectivo_query)

    # El efectivo esperado en caja descuenta gastos en EFECTIVO, celulares, CH y USA
    resumen['efectivo_esperado'] = (resumen['total_base'] + resumen['total_efectivo']) - resumen['total_gastos_efectivo'] - resumen['total_unidades_ch'] - resumen['total_unidades_usa'] - resumen['total_celulares']
    resumen['total_efectivo_contado'] = sum((a.efectivo_fisico_contado or 0) for a in arqueos)
    resumen['total_diferencia_efectivo'] = sum((a.diferencia_efectivo or 0) for a in arqueos)

    # Obtener todas las ventas del periodo para el detalle en la "tirilla" (unificado)
    ventas_query = Sale.query.filter(
        db.func.date(Sale.fecha_venta) >= fecha_inicio,
        db.func.date(Sale.fecha_venta) <= fecha_fin,
        Sale.tipo_venta.in_(['general', 'mixto'])
    )
    
    ventas_periodo = ventas_query.order_by(Sale.fecha_venta.asc()).all()

    fecha_generacion = obtener_hora_bogota().strftime('%Y-%m-%d %H:%M')

    # Procesar lógica de unidades CH y USA
    desglose_ch, total_general_ch = procesar_unidades_ch(ventas_periodo)
    desglose_usa, total_general_usa = procesar_unidades_usa(ventas_periodo)
    
    # Obtener todos los gastos del periodo para el reporte detallado
    gastos_periodo = Expense.query.filter(
        db.func.date(Expense.fecha_gasto) >= fecha_inicio,
        db.func.date(Expense.fecha_gasto) <= fecha_fin
    ).order_by(Expense.fecha_gasto.asc()).all()

    return render_template(
        'arqueo/reporte.html',
        arqueos=arqueos,
        resumen=resumen,
        fecha_inicio=fecha_inicio_str,
        fecha_fin=fecha_fin_str,
        fecha_generacion=fecha_generacion,
        ventas_periodo=ventas_periodo,
        desglose_ch=desglose_ch,
        total_general_ch=total_general_ch,
        desglose_usa=desglose_usa,
        total_general_usa=total_general_usa,
        gastos_periodo=gastos_periodo
    )

@arqueo_bp.route('/anular/<int:id>', methods=['POST'])
@login_required
@admin_required
def anular(id):
    arqueo = ArqueoCaja.query.get_or_404(id)
    fecha_str = arqueo.fecha_arqueo.strftime('%Y-%m-%d')
    try:
        db.session.delete(arqueo)
        db.session.commit()
        flash(f'El cierre de arqueo del día {fecha_str} fue anulado exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Ocurrió un error al anular el cierre de arqueo.', 'danger')
    
    fecha_inicio = request.args.get('fecha_inicio', fecha_str)
    fecha_fin = request.args.get('fecha_fin', fecha_str)
    return redirect(url_for('arqueo_bp.reporte', fecha_inicio=fecha_inicio, fecha_fin=fecha_fin))
