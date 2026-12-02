from flask import Blueprint, render_template, abort, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from models import db, Product, ProductVariant, Sale, User, Maneo, SaleDetail, SalePayment, StockAdjustment, Expense, ServerPayment, obtener_hora_bogota
from sqlalchemy.sql import func
from werkzeug.security import generate_password_hash
from decorators import admin_required
from decimal import Decimal
from utils import safe_int, safe_float, safe_decimal

admin_bp = Blueprint('admin_bp', __name__)

from app import csrf

@admin_bp.route('/confirmar-pago-servidor', methods=['GET', 'POST'])
@csrf.exempt
def confirmar_pago_servidor():
    from app import confirmar_pago_servidor_app
    return confirmar_pago_servidor_app()


@admin_bp.route('/marcar-pago-servidor-manual', methods=['POST'])
@login_required
@admin_required
def marcar_pago_servidor_manual():
    ahora = obtener_hora_bogota()
    anio = ahora.year
    mes = ahora.month
    
    pago = ServerPayment.query.filter_by(anio=anio, mes=mes).first()
    if not pago:
        pago = ServerPayment(
            anio=anio,
            mes=mes,
            estado='pagado',
            fecha_pago=ahora,
            observacion='Marcado manualmente desde el panel de administración'
        )
        db.session.add(pago)
    else:
        pago.estado = 'pagado'
        pago.fecha_pago = ahora
        pago.observacion = 'Actualizado manualmente desde el panel de administración'
        
    db.session.commit()
    flash(f'El pago del servidor para el mes actual ({mes}/{anio}) se ha marcado como PAGADO correctamente.', 'success')
    return redirect(request.referrer or url_for('index'))

@admin_bp.route('/vendedores', methods=['GET', 'POST'])
@login_required
@admin_required
def vendedores():
    if request.method == 'POST':
        nombre = request.form.get('nombre')
        email = request.form.get('email')
        telefono = request.form.get('telefono')
        password = request.form.get('password')
        rol = request.form.get('rol', 'vendedor')
        
        # Se previene registrar vendedores con un mismo email para preservar la unicidad de las credenciales de acceso
        if User.query.filter_by(email=email).first():
            flash('Acción Denegada: Ese correo ya le pertenece a otro usuario.', 'danger')
        else:
            try:
                # Se aplica un hash a la contraseña para evitar guardar texto plano, previniendo exposición en caso de brechas
                nuevo_usuario = User(
                    nombre=nombre.strip(),
                    email=email.strip(),
                    telefono=telefono.strip() if telefono else None,
                    password_hash=generate_password_hash(password),
                    rol=rol
                )
                db.session.add(nuevo_usuario)
                db.session.commit()
                flash(f"¡Usuario '{nombre}' registrado con rol '{rol}' exitosamente!", "success")
            except Exception as e:
                db.session.rollback()
                flash('Ocurrió un error en la base de datos al intentar registrar al usuario.', 'danger')
            
        return redirect(url_for('admin_bp.vendedores'))
        
    # Mostramos todos los usuarios activos (incluyendo administradores y vendedores) excluyendo solo los eliminados
    lista_vendedores = User.query.filter(User.rol != 'eliminado').order_by(User.rol.asc(), User.nombre.asc()).all()
    return render_template('admin/vendedores.html', vendedores=lista_vendedores)

@admin_bp.route('/vendedores/<int:id>/eliminar', methods=['POST'])
@login_required
@admin_required
def eliminar_vendedor(id):
    usuario = User.query.get_or_404(id)
    if usuario.rol == 'admin':
        flash("No puedes eliminar al administrador.", "danger")
        return redirect(url_for('admin_bp.vendedores'))
        
    try:
        # En lugar de hacer un delete() duro que rompe las llaves foráneas (ventas, facturas), hacemos un soft delete
        usuario.rol = 'eliminado'
        usuario.email = f"eliminado_{usuario.id}_{usuario.email}"
        db.session.commit()
        flash(f"¡Usuario '{usuario.nombre}' eliminado exitosamente!", "success")
    except Exception as e:
        db.session.rollback()
        flash("Ocurrió un error al intentar eliminar el usuario.", "danger")
        
    return redirect(url_for('admin_bp.vendedores'))

@admin_bp.route('/dashboard')
@login_required
@admin_required
def dashboard():
    # Se obtienen métricas clave para que el administrador tenga un resumen rápido de las operaciones del negocio
    total_productos = Product.query.count()
    
    # Productos de Accesorios (Tienda) con stock bajo (<= 3 unidades) considerando variantes
    from sqlalchemy import or_, and_
    has_variants = db.session.query(ProductVariant.id).filter(ProductVariant.product_id == Product.id).exists()
    low_variant_exists = db.session.query(ProductVariant.id).filter(
        ProductVariant.product_id == Product.id,
        ProductVariant.cantidad_stock <= 3
    ).exists()
    productos_bajo_stock = Product.query.filter(
        Product.tipo_inventario == 'tienda',
        or_(
            low_variant_exists,
            and_(~has_variants, Product.cantidad_stock <= 3)
        )
    ).count()

    pendientes_maneos = Maneo.query.filter_by(estado='PENDIENTE').all()
    maneos_activos_accesorios = sum(1 for m in pendientes_maneos if not m.producto or m.producto.tipo_inventario != 'celulares')
    maneos_activos_celulares = sum(1 for m in pendientes_maneos if m.producto and m.producto.tipo_inventario == 'celulares')
    maneos_activos = len(pendientes_maneos)
    
    # Soporte de Filtro Temporal: Quincenas, Meses, Hoy, etc.
    import calendar
    from datetime import datetime, timedelta

    periodo = request.args.get('periodo', 'quincena_actual')
    fecha_inicio_param = request.args.get('fecha_inicio', '').strip()
    fecha_fin_param = request.args.get('fecha_fin', '').strip()

    hoy = obtener_hora_bogota()
    dt_inicio = None
    dt_fin = None
    periodo_label = "Quincena Actual"

    MESES_ES = {
        1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril", 5: "Mayo", 6: "Junio",
        7: "Julio", 8: "Agosto", 9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre"
    }

    if fecha_inicio_param and fecha_fin_param:
        try:
            dt_inicio = datetime.strptime(fecha_inicio_param, '%Y-%m-%d')
            dt_fin = datetime.strptime(fecha_fin_param, '%Y-%m-%d') + timedelta(days=1)
            periodo = 'personalizado'
            periodo_label = f"{fecha_inicio_param} a {fecha_fin_param}"
        except ValueError:
            dt_inicio = None

    if not dt_inicio and periodo != 'personalizado':
        if periodo == 'hoy':
            dt_inicio = hoy.replace(hour=0, minute=0, second=0, microsecond=0)
            dt_fin = dt_inicio + timedelta(days=1)
            periodo_label = f"Hoy ({hoy.strftime('%d/%m/%Y')})"
        elif periodo == 'quincena_anterior':
            if hoy.day <= 15:
                primer_dia_este_mes = hoy.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                ultimo_dia_mes_ant = primer_dia_este_mes - timedelta(days=1)
                dt_inicio = ultimo_dia_mes_ant.replace(day=16, hour=0, minute=0, second=0, microsecond=0)
                dt_fin = primer_dia_este_mes
                nombre_mes = MESES_ES.get(dt_inicio.month, '')
                periodo_label = f"Quincena Anterior (16 al {ultimo_dia_mes_ant.day} {nombre_mes})"
            else:
                dt_inicio = hoy.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                dt_fin = hoy.replace(day=16, hour=0, minute=0, second=0, microsecond=0)
                nombre_mes = MESES_ES.get(hoy.month, '')
                periodo_label = f"Quincena Anterior (1 al 15 {nombre_mes})"
        elif periodo == 'quincena_actual':
            nombre_mes = MESES_ES.get(hoy.month, '')
            if hoy.day <= 15:
                dt_inicio = hoy.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
                dt_fin = hoy.replace(day=16, hour=0, minute=0, second=0, microsecond=0)
                periodo_label = f"Quincena Actual (1 al 15 {nombre_mes})"
            else:
                dt_inicio = hoy.replace(day=16, hour=0, minute=0, second=0, microsecond=0)
                dias_en_mes = calendar.monthrange(hoy.year, hoy.month)[1]
                dt_fin = hoy.replace(day=dias_en_mes, hour=23, minute=59, second=59, microsecond=999999) + timedelta(seconds=1)
                periodo_label = f"Quincena Actual (16 al {dias_en_mes} {nombre_mes})"
        elif periodo == 'todo':
            dt_inicio = None
            dt_fin = None
            periodo_label = "Histórico Total"
        else: # default: este_mes
            periodo = 'este_mes'
            dt_inicio = hoy.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            dias_en_mes = calendar.monthrange(hoy.year, hoy.month)[1]
            dt_fin = hoy.replace(day=dias_en_mes, hour=23, minute=59, second=59, microsecond=999999) + timedelta(seconds=1)
            nombre_mes = MESES_ES.get(hoy.month, '')
            periodo_label = f"Mes Actual ({nombre_mes} {hoy.year})"

    sales_query = db.session.query(func.sum(Sale.monto_total))
    count_query = Sale.query

    if dt_inicio:
        sales_query = sales_query.filter(Sale.fecha_venta >= dt_inicio)
        count_query = count_query.filter(Sale.fecha_venta >= dt_inicio)
    if dt_fin:
        sales_query = sales_query.filter(Sale.fecha_venta < dt_fin)
        count_query = count_query.filter(Sale.fecha_venta < dt_fin)

    total_ventas = sales_query.scalar() or 0.0
    conteo_ventas = count_query.count()

    return render_template('admin/dashboard.html', 
                           total_productos=total_productos,
                           productos_bajo_stock=productos_bajo_stock,
                           total_ventas=total_ventas,
                           conteo_ventas=conteo_ventas,
                           maneos_activos=maneos_activos,
                           maneos_activos_accesorios=maneos_activos_accesorios,
                           maneos_activos_celulares=maneos_activos_celulares,
                           periodo=periodo,
                           periodo_label=periodo_label,
                           fecha_inicio=fecha_inicio_param,
                           fecha_fin=fecha_fin_param)

@admin_bp.route('/maneos')
@login_required
def maneos():
    tipo = (request.args.get('tipo') or 'accesorios').strip().lower()
    if tipo not in ('accesorios', 'celulares'):
        tipo = 'accesorios'

    todos_maneos = Maneo.query.order_by(Maneo.fecha_prestamo.desc()).all()
    if tipo == 'celulares':
        lista_maneos = [m for m in todos_maneos if m.producto and m.producto.tipo_inventario == 'celulares']
    else:
        lista_maneos = [m for m in todos_maneos if not m.producto or m.producto.tipo_inventario != 'celulares']

    # Priorizar PENDIENTE temporalmente
    lista_maneos.sort(key=lambda m: 0 if m.estado == 'PENDIENTE' else 1)

    total_pendientes = sum(1 for m in lista_maneos if m.estado == 'PENDIENTE')
    unidades_prestadas = sum((m.cantidad or 0) for m in lista_maneos if m.estado == 'PENDIENTE')
    locales_activos = len(set(m.local_vecino for m in lista_maneos if m.estado == 'PENDIENTE' and m.local_vecino))

    productos = Product.query.order_by(Product.nombre).all()
    return render_template('admin/maneos.html',
                           maneos=lista_maneos,
                           productos=productos,
                           total_pendientes=total_pendientes,
                           unidades_prestadas=unidades_prestadas,
                           locales_activos=locales_activos,
                           tipo_maneo=tipo)

@admin_bp.route('/maneos/prestar', methods=['POST'])
@login_required
def maneos_prestar():
    sku = request.form.get('sku')
    cantidad = safe_int(request.form.get('cantidad'), 0)
    local_vecino = request.form.get('local_vecino')
    variant_id_str = request.form.get('variant_id')
    tipo_maneo = (request.form.get('tipo_maneo') or 'accesorios').strip().lower()
    if tipo_maneo not in ('accesorios', 'celulares'):
        tipo_maneo = 'accesorios'

    if not sku:
        flash('Asegúrate de escanear o ingresar un SKU válido.', 'danger')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    producto = Product.query.filter_by(sku=sku.strip()).first()
    if not producto:
        flash(f'Error: El producto con SKU "{sku}" no existe en el catálogo.', 'danger')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    es_cel_prod = (producto.tipo_inventario == 'celulares')
    if tipo_maneo == 'celulares' and not es_cel_prod:
        flash(f'"{producto.nombre}" es un accesorio. Regístralo en Maneos de Accesorios.', 'warning')
        return redirect(url_for('admin_bp.maneos', tipo='celulares'))
    if tipo_maneo == 'accesorios' and es_cel_prod:
        flash(f'"{producto.nombre}" es un celular. Regístralo en Maneos de Celulares.', 'warning')
        return redirect(url_for('admin_bp.maneos', tipo='accesorios'))

    # Determinar si se seleccionó una variante
    variante = None
    if variant_id_str and variant_id_str.strip():
        variante = ProductVariant.query.get(int(variant_id_str))
        if not variante or variante.product_id != producto.id:
            flash('La subcategoría seleccionada no pertenece a este producto.', 'danger')
            return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))
        
        if variante.cantidad_stock < cantidad:
            flash(f'Stock insuficiente en la subcategoría "{variante.nombre_variante}" para prestar {cantidad} uds. (Stock actual: {variante.cantidad_stock}).', 'danger')
            return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))
    else:
        if producto.cantidad_stock < cantidad:
            flash(f'Stock insuficiente para prestar {cantidad} unids. (Stock actual: {producto.cantidad_stock}).', 'danger')
            return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    try:
        # Descontar stock de la variante o del producto base
        if variante:
            stock_anterior = variante.cantidad_stock
            variante.cantidad_stock -= cantidad
        else:
            stock_anterior = producto.cantidad_stock
            producto.cantidad_stock -= cantidad

        nuevo_maneo = Maneo(
            product_id=producto.id,
            variant_id=variante.id if variante else None,
            local_vecino=local_vecino.strip(),
            cantidad=cantidad,
            estado='PENDIENTE'
        )
        db.session.add(nuevo_maneo)

        # Registro en el Kardex
        ajuste = StockAdjustment(
            product_id=producto.id,
            admin_id=current_user.id,
            tipo_movimiento=f'Préstamo (Maneo) a {local_vecino}' + (f' [{variante.nombre_variante}]' if variante else ''),
            stock_anterior=stock_anterior,
            stock_nuevo=variante.cantidad_stock if variante else producto.cantidad_stock
        )
        db.session.add(ajuste)

        db.session.commit()
        flash('Maneo registrado y stock descontado exitosamente.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al registrar el maneo. Transacción revertida.', 'danger')

    return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

@admin_bp.route('/maneos/facturar/<int:id>', methods=['POST'])
@login_required
def maneos_facturar(id):
    maneo = Maneo.query.get_or_404(id)
    tipo_maneo = 'celulares' if (maneo.producto and maneo.producto.tipo_inventario == 'celulares') else 'accesorios'
    if maneo.estado != 'PENDIENTE':
        flash('Este maneo ya fue resuelto.', 'warning')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))
    
    # Determinar precios según variante o producto base
    if maneo.variante:
        precio_sugerido_ref = float(maneo.variante.precio_sugerido or maneo.producto.precio_sugerido)
        precio_costo_ref = float(maneo.variante.precio_costo or maneo.producto.precio_costo)
        precio_minimo_ref = float(maneo.variante.precio_minimo or maneo.producto.precio_minimo)
    else:
        precio_sugerido_ref = float(maneo.producto.precio_sugerido)
        precio_costo_ref = float(maneo.producto.precio_costo)
        precio_minimo_ref = float(maneo.producto.precio_minimo)

    precio_venta = safe_float(request.form.get('precio_venta'), precio_sugerido_ref)
    cantidad_vendida = safe_int(request.form.get('cantidad_vendida'), maneo.cantidad)

    if cantidad_vendida <= 0 or cantidad_vendida > maneo.cantidad:
        flash(f'Operación rechazada: La cantidad vendida ({cantidad_vendida}) es inválida.', 'danger')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    precio_limite = precio_costo_ref if current_user.rol == 'admin' else precio_minimo_ref

    if float(precio_venta) < float(precio_limite):
        flash(f'Operación rechazada: El precio ingresado (${precio_venta}) es menor al límite autorizado para tu perfil de usuario (${precio_limite}).', 'danger')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    try:
        cantidad_no_vendida = maneo.cantidad - cantidad_vendida

        maneo.estado = 'FACTURADO'
        maneo.fecha_resolucion = obtener_hora_bogota()

        # Si hubo un cobro parcial, las unidades restantes vuelven al inventario
        if cantidad_no_vendida > 0:
            if maneo.variante:
                stock_anterior = maneo.variante.cantidad_stock
                maneo.variante.cantidad_stock += cantidad_no_vendida
                stock_nuevo = maneo.variante.cantidad_stock
            else:
                stock_anterior = maneo.producto.cantidad_stock
                maneo.producto.cantidad_stock += cantidad_no_vendida
                stock_nuevo = maneo.producto.cantidad_stock

            variante_label = f' [{maneo.variante.nombre_variante}]' if maneo.variante else ''
            ajuste_retorno = StockAdjustment(
                product_id=maneo.product_id,
                admin_id=current_user.id,
                tipo_movimiento=f'Dev. Parcial de Maneo ({maneo.local_vecino}){variante_label}',
                stock_anterior=stock_anterior,
                stock_nuevo=stock_nuevo
            )
            db.session.add(ajuste_retorno)
            
            # Actualizamos la cantidad del maneo a la realmente facturada para que el historial sea claro
            maneo.cantidad = cantidad_vendida

        metodo_pago_seleccionado = request.form.get('metodo_pago', 'efectivo')
        
        # Registrar la venta real del Maneo en la caja correspondiente (celulares o general/accesorios)
        nueva_venta = Sale(
            vendedor_id=current_user.id,
            monto_total=(precio_venta * cantidad_vendida),
            metodo_pago=metodo_pago_seleccionado,
            tipo_venta='celulares' if tipo_maneo == 'celulares' else 'general'
        )
        db.session.add(nueva_venta)
        db.session.flush() # forzar DB a darnos un ID para nueva_venta
        
        detalle = SaleDetail(
            sale_id=nueva_venta.id,
            product_id=maneo.product_id,
            variant_id=maneo.variant_id,
            cantidad_vendida=cantidad_vendida,
            precio_venta_final=precio_venta
        )
        db.session.add(detalle)

        # Registrar el pago en SalePayment para consistencia con pagos mixtos
        pago = SalePayment(
            sale_id=nueva_venta.id,
            metodo_pago=metodo_pago_seleccionado,
            monto=(precio_venta * cantidad_vendida)
        )
        db.session.add(pago)
        
        db.session.commit()

        if cantidad_no_vendida > 0:
            flash(f'Maneo facturado parcialmente. Se registró la venta de ${precio_venta * cantidad_vendida} y se devolvieron {cantidad_no_vendida} uds al inventario.', 'success')
        else:
            flash(f'Maneo facturado totalmente. Se registró la venta de ${precio_venta * cantidad_vendida} en la caja.', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error al facturar el maneo.', 'danger')

    return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

@admin_bp.route('/api/maneos/buscar_productos', methods=['GET'])
@login_required
def api_maneos_buscar_productos():
    """Búsqueda en vivo (mínimo 2 caracteres) por Nombre, Subcategoría/Variante, SKU o IMEI para Maneos."""
    q = (request.args.get('q') or '').strip()
    tipo = (request.args.get('tipo') or '').strip().lower()
    if len(q) < 2:
        return jsonify([])

    from sqlalchemy import or_
    term = f"%{q}%"
    variant_match = db.session.query(ProductVariant.id).filter(
        ProductVariant.product_id == Product.id,
        ProductVariant.nombre_variante.ilike(term)
    ).exists()

    if tipo == 'celulares':
        tipos_permitidos = ['celulares']
    elif tipo == 'accesorios':
        tipos_permitidos = ['tienda']
    else:
        tipos_permitidos = ['tienda', 'celulares']

    productos = Product.query.filter(
        Product.tipo_inventario.in_(tipos_permitidos),
        or_(
            Product.nombre.ilike(term),
            Product.sku.ilike(term),
            Product.imei.ilike(term),
            Product.imei2.ilike(term),
            Product.modelo_celular.ilike(term),
            variant_match
        )
    ).order_by(Product.nombre.asc()).limit(25).all()

    q_lower = q.lower()
    resultados = []
    for p in productos:
        if '-OLD-' in (p.sku or '') or '-OLD-' in (p.imei or ''):
            continue
        if p.total_stock <= 0:
            continue

        variantes_list = [
            {'id': v.id, 'nombre': v.nombre_variante, 'stock': v.cantidad_stock}
            for v in p.variantes
        ] if p.variantes else []

        # Si el término buscado coincide directamente con alguna subcategoría con stock, mostrarla también destacada
        matched_var = None
        for v in variantes_list:
            if q_lower in (v['nombre'] or '').lower() and (v['stock'] or 0) > 0:
                matched_var = v
                break

        resultados.append({
            'id': p.id,
            'nombre': p.nombre,
            'sku': p.sku,
            'imei': p.imei or '',
            'tipo_inventario': p.tipo_inventario,
            'stock': p.total_stock,
            'matched_variant': matched_var,
            'variantes': variantes_list
        })
        if len(resultados) >= 12:
            break

    return jsonify(resultados)


@admin_bp.route('/maneos/devolver/<int:id>', methods=['POST'])
@login_required
def maneos_devolver(id):
    maneo = Maneo.query.get_or_404(id)
    tipo_maneo = 'celulares' if (maneo.producto and maneo.producto.tipo_inventario == 'celulares') else 'accesorios'
    if maneo.estado != 'PENDIENTE':
        flash('Este maneo ya fue resuelto.', 'warning')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    cantidad_devuelta = safe_int(request.form.get('cantidad_devuelta'), maneo.cantidad)

    if cantidad_devuelta <= 0:
        flash('La cantidad a devolver debe ser mayor a 0.', 'danger')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    if cantidad_devuelta > maneo.cantidad:
        flash(f'No puedes devolver más de {maneo.cantidad} unidades (las que están prestadas).', 'danger')
        return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

    try:
        # Devolver stock a la variante o al producto base
        if maneo.variante:
            stock_anterior = maneo.variante.cantidad_stock
            maneo.variante.cantidad_stock += cantidad_devuelta
            stock_nuevo = maneo.variante.cantidad_stock
        else:
            stock_anterior = maneo.producto.cantidad_stock
            maneo.producto.cantidad_stock += cantidad_devuelta
            stock_nuevo = maneo.producto.cantidad_stock

        variante_label = f' [{maneo.variante.nombre_variante}]' if maneo.variante else ''

        # Registro en el Kardex del retorno
        ajuste = StockAdjustment(
            product_id=maneo.product_id,
            admin_id=current_user.id,
            tipo_movimiento=f'Devolución de Maneo ({maneo.local_vecino}){variante_label}',
            stock_anterior=stock_anterior,
            stock_nuevo=stock_nuevo
        )
        db.session.add(ajuste)

        # Determinar si es devolución total o parcial
        if cantidad_devuelta >= maneo.cantidad:
            # Devolución total: se cierra el maneo
            maneo.estado = 'DEVUELTO'
            maneo.fecha_resolucion = obtener_hora_bogota()
            db.session.commit()
            flash(f'Maneo cerrado. Se devolvieron {cantidad_devuelta} unidades al inventario.', 'success')
        else:
            # Devolución parcial: se reduce la cantidad y el maneo sigue PENDIENTE
            unidades_restantes = maneo.cantidad - cantidad_devuelta
            maneo.cantidad = unidades_restantes
            db.session.commit()
            flash(f'Devolución parcial registrada. Se devolvieron {cantidad_devuelta} uds al inventario. Quedan {unidades_restantes} uds pendientes de cobrar.', 'info')

    except Exception as e:
        db.session.rollback()
        flash('Error al procesar la devolución.', 'danger')

    return redirect(url_for('admin_bp.maneos', tipo=tipo_maneo))

@admin_bp.route('/balance-financiero', methods=['GET', 'POST'])
@login_required
@admin_required
def balance_financiero():
    if request.method == 'POST':
        fecha_inicio_str = request.form.get('fecha_inicio')
        fecha_fin_str = request.form.get('fecha_fin')
    else:
        fecha_inicio_str = request.args.get('fecha_inicio')
        fecha_fin_str = request.args.get('fecha_fin')

    hoy = obtener_hora_bogota()
    import calendar
    if not fecha_inicio_str or not fecha_fin_str:
        # Por defecto, el mes actual
        primer_dia = hoy.replace(day=1)
        ultimo_dia_mes = calendar.monthrange(hoy.year, hoy.month)[1]
        ultimo_dia = hoy.replace(day=ultimo_dia_mes)
        
        fecha_inicio_str = primer_dia.strftime('%Y-%m-%d')
        fecha_fin_str = ultimo_dia.strftime('%Y-%m-%d')

    from datetime import datetime, timedelta
    try:
        inicio_dt = datetime.strptime(fecha_inicio_str, '%Y-%m-%d')
        fin_dt = datetime.strptime(fecha_fin_str, '%Y-%m-%d')
        # Avanzamos límite al inicio del siguiente día matemáticamente
        fin_dt_query = fin_dt + timedelta(days=1)
    except ValueError:
        flash("Formato de fecha inválido.", "danger")
        return redirect(url_for('admin_bp.dashboard'))

    # 1. Ventas Totales
    ventas_query = Sale.query.filter(Sale.fecha_venta >= inicio_dt, Sale.fecha_venta < fin_dt_query).all()
    
    ventas_efectivo = sum(v.monto_total for v in ventas_query if v.metodo_pago == 'efectivo')
    ventas_transferencia = sum(v.monto_total for v in ventas_query if v.metodo_pago in ['transferencia', 'nequi', 'bancolombia', 'daviplata'])
    total_ingresos = ventas_efectivo + ventas_transferencia

    # 2. Costo de Mercancía Vendida (COGS)
    detalles_query = SaleDetail.query.join(Sale).filter(
        Sale.fecha_venta >= inicio_dt,
        Sale.fecha_venta < fin_dt_query
    ).all()
    
    costos_directos = Decimal('0.00')
    for d in detalles_query:
        if d.nombre_manual:
            # Producto manual prestado
            costos_directos += (d.precio_costo_manual or 0) * d.cantidad_vendida
        elif d.variant_id:
            # Producto con variante: Priorizar costo de variante, luego producto
            v = d.variante
            p = d.producto
            if v and p:
                costo_u = v.precio_costo if v.precio_costo is not None else (p.precio_costo or 0)
                costos_directos += Decimal(str(costo_u)) * d.cantidad_vendida
        elif d.product_id:
            # Producto base sin variante
            p = d.producto
            if p:
                costos_directos += (p.precio_costo or 0) * d.cantidad_vendida

    # 3. Costos Indirectos y Gastos Operativos
    gastos_query = Expense.query.filter(Expense.fecha_gasto >= inicio_dt, Expense.fecha_gasto < fin_dt_query).all()
    
    costos_indirectos = sum(g.monto for g in gastos_query if g.tipo_gasto == 'Costo Indirecto')
    gastos_operacionales = sum(g.monto for g in gastos_query if g.tipo_gasto == 'Gasto Diario')
    
    total_salidas = float(costos_directos) + float(costos_indirectos) + float(gastos_operacionales)
    balance_neto = float(total_ingresos) - total_salidas

    datos_financieros = {
        'ventas_efectivo': float(ventas_efectivo),
        'ventas_transferencia': float(ventas_transferencia),
        'total_ingresos': float(total_ingresos),
        'costos_directos': float(costos_directos),
        'costos_indirectos': float(costos_indirectos),
        'gastos_operacionales': float(gastos_operacionales),
        'total_salidas': total_salidas,
        'balance_neto': balance_neto
    }

    return render_template(
        'admin/balance_reporte.html',
        fecha_inicio=fecha_inicio_str,
        fecha_fin=fecha_fin_str,
        fecha_generacion=hoy.strftime('%Y-%m-%d %H:%M'),
        datos=datos_financieros
    )

@admin_bp.route('/configuracion-servidor-zenic', methods=['GET', 'POST'])
@login_required
@admin_required
def configuracion_servidor_zenic():
    import os
    from flask import current_app
    
    env_path = os.path.join(current_app.root_path, '.env')
    
    if request.method == 'POST':
        valor_mensual = request.form.get('valor_mensual', '100.000').strip()
        dia_vencimiento = request.form.get('dia_vencimiento', '15').strip()
        dias_gabela = request.form.get('dias_gabela', '5').strip()
        whatsapp_num = request.form.get('whatsapp_num', '573115643557').strip()
        llave_breb = request.form.get('llave_breb', '@QEI910').strip()
        numero_nequi = request.form.get('numero_nequi', '3001234567').strip()
        anio_inicio = request.form.get('anio_inicio', '2027').strip()
        
        env_content = f"""VALOR_MENSUALIDAD_SERVIDOR={valor_mensual}
DIA_VENCIMIENTO_SERVIDOR={dia_vencimiento}
DIAS_GABELA={dias_gabela}
NUMERO_WHATSAPP_PROVEEDOR={whatsapp_num}
LLAVE_BREB={llave_breb}
NUMERO_NEQUI={numero_nequi}
ANIO_INICIO_COBRO_SERVIDOR={anio_inicio}
"""
        try:
            with open(env_path, 'w', encoding='utf-8') as f:
                f.write(env_content)
                
            current_app.config['VALOR_MENSUALIDAD_SERVIDOR'] = valor_mensual
            current_app.config['DIA_VENCIMIENTO_SERVIDOR'] = int(dia_vencimiento)
            current_app.config['DIAS_GABELA'] = int(dias_gabela)
            current_app.config['NUMERO_WHATSAPP_PROVEEDOR'] = whatsapp_num
            current_app.config['LLAVE_BREB'] = llave_breb
            current_app.config['NUMERO_NEQUI'] = numero_nequi
            current_app.config['ANIO_INICIO_COBRO_SERVIDOR'] = int(anio_inicio)
            
            flash('¡Configuración del servidor guardada exitosamente!', 'success')
        except Exception as e:
            flash(f'Error al guardar la configuración: {str(e)}', 'danger')
            
        return redirect(url_for('admin_bp.configuracion_servidor_zenic'))
        
    ahora = obtener_hora_bogota()
    historial_pagos = ServerPayment.query.order_by(ServerPayment.anio.desc(), ServerPayment.mes.desc()).all()
    
    return render_template(
        'admin/config_servidor_zenic.html',
        valor_mensual=current_app.config.get('VALOR_MENSUALIDAD_SERVIDOR', '100.000'),
        dia_vencimiento=current_app.config.get('DIA_VENCIMIENTO_SERVIDOR', 15),
        dias_gabela=current_app.config.get('DIAS_GABELA', 5),
        whatsapp_num=current_app.config.get('NUMERO_WHATSAPP_PROVEEDOR', '573115643557'),
        llave_breb=current_app.config.get('LLAVE_BREB', '@QEI910'),
        numero_nequi=current_app.config.get('NUMERO_NEQUI', '3505422186'),
        anio_inicio=current_app.config.get('ANIO_INICIO_COBRO_SERVIDOR', 2027),
        historial_pagos=historial_pagos
    )
